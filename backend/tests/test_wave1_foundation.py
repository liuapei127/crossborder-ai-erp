"""Wave 1 共享契约，使用与原验收用例相同的独立演示库。"""
from datetime import date
from decimal import Decimal
import json

from fastapi.testclient import TestClient
from tests.replenishment_requests import confirmation
import pytest
from sqlalchemy import func, select

from app.ai.graphs import copilot_graph, replenishment_investigation
from app.core.database import SessionLocal
from app.core.security import ACTIONS, MODULES, get_current_user
from app.domains.inventory import service as inventory
from app.domains.system.router import create_handoff_todo
from app.main import app
from app.models import (
    AdAutomationRule, AdCampaign, AdCreativeAsset, AdDailyFact, AdDaypartingPolicy, AdKeywordFact,
    AuditLog, CustomerTicket, ExchangeRateVersion, FbaShipmentPlan, FinancialTransaction, FreightBill,
    HandoffTodo, InventoryBalance, InventoryTransaction, Listing, OffsiteAdRecord, PaymentRequest,
    ProductReview, PurchaseOrder, RolePermission, SKU, SalesOrder, SettlementBatch, Supplier, SupplierQuote, User,
)
from app.seed import FBA_US, SZ, UK, US, upgrade_demo

client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_db(monkeypatch, fresh_demo_db):
    monkeypatch.setattr(replenishment_investigation, "_choose", lambda *a: None)
    monkeypatch.setattr(copilot_graph, "invoke_qwen_text",
                            lambda *args, **kwargs: (kwargs["fallback_text"], "deterministic-fallback"))


def api(method, path, user="u-admin", data=None, expected=200):
    response = client.request(method, "/api/" + path, headers={"X-Demo-User": user}, json=data)
    assert response.status_code == expected, response.text
    return response.json()


def login(name, password="123456", expected=200):
    return api("POST", "system/auth/login", data=dict(username=name, password=password), expected=expected)


def inbox(user):
    return api("GET", "system/todos", user)


def test_all_accounts_profiles_and_initial_handoffs():
    matrix = [
        ("admin", "admin", "dashboard", 1, ["*"], ["*"]),
        ("boss", "approver", "dashboard", 2, ["*"], ["*"]),
        ("us_ops", "operator", "sales", 2, [US], [SZ, FBA_US]),
        ("us_ads", "ads_specialist", "ads", 1, [US], [SZ, FBA_US]),
        ("cs_amy", "sales_cs", "rma", 3, [US, UK], [SZ, FBA_US, "wh-fba-uk"]),
        ("buyer_li", "buyer", "procurement", 2, ["*"], [SZ, FBA_US, "wh-fba-uk"]),
        ("wh_wang", "warehouse", "inventory", 2, ["*"], [SZ]),
        ("fin_wu", "finance", "finance", 4, ["*"], ["*"]),
    ]
    employees = api("GET", "system/users")["items"]
    assert len(employees) == 9 and all("password" not in item for item in employees)
    ids = set()
    for name, role, home, count, stores, warehouses in matrix:
        profile = login(name)
        assert profile == api("GET", "system/me", profile["user_id"])
        assert profile["role"] == role and profile["job_title"] and profile["sop_hint"]
        assert profile["home_module"] == home and home in profile["allowed_modules"]
        assert profile["allowed_store_ids"] == stores and profile["allowed_warehouse_ids"] == warehouses
        assert profile["can_view_cost"] == (role in {"admin", "approver", "buyer", "finance"})
        assert profile["can_view_money"] == (role != "warehouse")
        todos = inbox(name)
        assert profile["unread_todo_count"] == todos["unread_count"] == todos["open_count"] == count
        ids.update(t["id"] for t in todos["items"])
    assert len(ids) == 17
    assert client.get("/api/system/me").json()["user_id"] == "u-admin"


def test_alias_login_logout_and_unknown_user():
    for alias in ("buyer", "warehouse", "finance"):
        assert login(alias) == login(f"u-{alias}") == api("GET", "system/me", alias)
    assert login("admin", "bad", 401)["detail"] == "账号或密码错误"
    login("missing", expected=401)
    for token in ("missing", ""):
        api("GET", "system/me", token, expected=401)
    assert api("POST", "system/auth/logout", "buyer") == {"demo": True, "ok": True}
    logs = api("GET", "system/audit-logs?action_prefix=system.logout&user_id=u-buyer")["items"]
    assert len(logs) == 1 and logs[0]["actor_role"] == "buyer"


def test_disable_and_admin_guards():
    path = "system/users/u-us-ads"
    api("PATCH", path, "boss", {"status": "disabled"}, 403)
    api("PATCH", path, data={"status": "disabled"})
    assert login("us_ads", expected=403)["detail"] == "该员工账号已停用，请联系系统管理员"
    api("GET", "system/me", "u-us-ads", expected=401)
    api("PATCH", "system/users/u-admin", data={"status": "disabled"}, expected=400)
    api("POST", "system/reset-demo-data", "boss", expected=403)
    logs = api("GET", "system/audit-logs?q=u-us-ads&action_prefix=system.login&result=denied&limit=1")["items"]
    assert len(logs) == 1 and logs[0]["actor_name"].startswith("林晓")
    api("PATCH", path, data={"status": "active"})
    assert login("us_ads")["user_id"] == "u-us-ads"


def test_employee_crud_and_password_redaction():
    body = dict(username="newuser", display_name="演示新人", role="sales_cs",
                allowed_store_ids=[UK], allowed_warehouse_ids=SZ)
    api("POST", "system/users", "buyer", body, 403)
    created = api("POST", "system/users", data=body)
    api("POST", "system/users", data=body, expected=409)
    assert login("newuser")["allowed_store_ids"] == [UK]
    changed = api("PATCH", "system/users/" + created["id"], data={
        "role": "operator", "password": "new-secret", "allowed_store_ids": [US], "display_name": "演示运营"})
    assert "password" not in changed
    login("newuser", expected=401)
    profile = login("newuser", "new-secret")
    assert profile["role"] == "operator" and profile["home_module"] == "sales"
    assert profile["allowed_store_ids"] == [US] and profile["display_name"] == "演示运营"
    assert "new-secret" not in str(api("GET", "system/audit-logs"))


def test_roles_change_immediately_and_validate():
    path = "system/roles/ads_specialist"
    data = dict(allowed_modules=["catalog", "inventory"], allowed_actions="download",
                home_module="inventory", sop_hint="复核库存")
    api("PUT", path, "us_ads", data, 403)
    api("PUT", path, data={"allowed_actions": ["bogus"]}, expected=400)
    api("PUT", path, data=data)
    me = api("GET", "system/me", "u-us-ads")
    assert login("us_ads") == me
    assert me["allowed_modules"] == data["allowed_modules"] and me["allowed_actions"] == ["download"]
    assert me["home_module"] == "inventory" and me["sop_hint"] == "复核库存"
    with SessionLocal() as db:
        employee = get_current_user("us_ads", db)
        employee.require_module_access("inventory")
        employee.require_action("download")
        with pytest.raises(PermissionError):
            employee.require_module_access("ads")
        with pytest.raises(PermissionError):
            employee.require_action("ads")
    api("PUT", "system/roles/admin", data={"allowed_actions": [], "allowed_modules": ["sales"]})
    admin = login("admin")
    assert admin["allowed_actions"] == list(ACTIONS) and admin["allowed_modules"] == list(MODULES)


def test_copilot_rejections_are_audited_before_invoking_tools(monkeypatch):
    monkeypatch.setattr(copilot_graph.tool_registry, "invoke", lambda *args, **kw: pytest.fail("拒绝前不应查询"))
    for user, question in [
        ("u-us-ads", "UK 广告"), ("u-us-ads", "英国站销量"), ("u-us-ads", "SKU-A400"),
        ("u-us-ads", "A400"), ("u-us-ops", "采购底价"), ("u-us-ads", "unit_cost"),
        ("u-cs-amy", "进货价"), ("u-warehouse", "COGS"), ("u-us-ops", "净利润"),
        ("u-us-ads", "purchase cost"), ("u-us-ops", "unit cost"),
    ]:
        answer = api("POST", "ai/chat", user, {"question": question})
        assert not answer["success"] and "权限拒绝" in answer["summary"] and not answer["evidence"]
        logs = api("GET", f"system/audit-logs?action_prefix=ai.permission_denied&result=denied&user_id={user}")["items"]
        assert logs[0]["trace_id"] == answer["trace_id"]


def test_allowed_ad_question_has_no_profit_evidence_or_draft_leak(monkeypatch):
    # Fixed decision day for the Dec 10 seed, including the overdue Dec 15 PO.
    from datetime import date as snapshot_date
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: snapshot_date(2026, 12, 16))
    response = api("POST", "ai/chat", "us_ads", {"question": "SKU-A100 广告 ACOS 和库存"})
    assert response["success"] and response["evidence"]
    assert not any(k in str(response) for k in ("get_profit_breakdown", "unit_cost", "GBP", "A400"))
    draft = api("POST", "ai/scenarios/smart_replenishment", data=confirmation(client, {"sku_code": "SKU-A100"}))["draft_ref"]
    assert api("GET", "ai/drafts", "us_ops")["items"] == []
    api("POST", "ai/scenarios/profit_attribution", "us_ops", {}, 403)
    result = api("POST", f"ai/drafts/{draft['draft_id']}/approve", "u-boss", {"approved": True})
    assert result["status"] == "executed"
    assert api("GET", "procurement/purchase-orders/" + result["executed_po_id"])["approved_by"] == "u-boss"


def test_mark_all_read_keeps_open_and_resolve_is_scoped():
    first = inbox("buyer")["items"][0]
    path = f"system/todos/{first['id']}/resolve"
    api("POST", path, "boss", expected=404)
    marked = api("POST", "system/todos/mark-all-read", "buyer")
    assert marked["unread_count"] == 0 and marked["open_count"] == 2
    assert login("buyer")["unread_todo_count"] == 0 and inbox("boss")["unread_count"] == 2
    done = api("POST", path, "buyer")["item"]
    assert done["status"] == "done" and done["is_read"] and done["resolved_at"]
    assert inbox("buyer")["items"][-1]["id"] == first["id"]
    api("POST", path, "buyer")
    assert len(api("GET", "system/audit-logs?action_prefix=system.todo_resolve")["items"]) == 1


def test_direct_assignment_precedes_role_and_scope_filters_apply_to_mark_read():
    with SessionLocal() as db:
        for ref, uid, store, wh in [("personal", "u-us-ads", US, SZ), ("hidden", "u-us-ads", UK, SZ),
                                   ("wrong-warehouse", "u-us-ads", US, "wh-fba-uk")]:
            create_handoff_todo(db, target_user_id=uid, target_role="operator", title=ref,
                                ref_id=ref, store_id=store, warehouse_id=wh, target_module="ads")
        db.commit()
    assert inbox("us_ops")["open_count"] == 2
    assert {t["ref_id"] for t in inbox("us_ads")["items"]} == {"personal", "A100"}
    api("POST", "system/todos/mark-all-read", "us_ads")
    with SessionLocal() as db:
        assert not db.scalar(select(HandoffTodo.is_read).where(HandoffTodo.ref_id == "hidden"))


def test_po_rejection_resubmission_approval_and_qc_handoff():
    path = "procurement/purchase-orders/po-2026-003/"
    po = api("POST", path + "submit", "buyer", {})
    assert inbox("boss")["items"][0]["ref_id"] == po["po_no"]
    assert api("GET", "procurement/purchase-orders/" + po["po_no"], "boss")["id"] == po["id"]
    api("POST", path + "reject", "boss", {"reason": "请重新核价"})
    rejection = inbox("buyer")["items"][0]
    assert rejection["ref_id"] == po["po_no"] and rejection["detail"] == "请重新核价"
    assert inbox("boss")["open_count"] == 2
    api("POST", path + "submit", "buyer", {})
    assert api("POST", path + "approve", "boss", {})["approved_by"] == "u-boss"
    assert inbox("warehouse")["items"][0]["ref_id"] == po["po_no"]
    body = dict(po_item_id="poi-003", passed_qty=79, damaged_qty=1, request_key="qc-003")
    for _ in range(2):
        api("POST", path + "receive", "warehouse", body)
    assert inbox("warehouse")["open_count"] == 2
    assert sum(t["todo_type"] == "qc_defect" for t in inbox("buyer")["items"]) == 1



def _once(db, fn, **params):
    txn, balance, replay = fn(db, **params)
    assert not replay
    again, after, replay = fn(db, **params)
    assert replay and txn.id == again.id and balance.id == after.id
    assert after.available == after.on_hand - after.reserved - after.inspection_hold - after.damaged >= 0
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.resource_id == txn.txn_no)) == 1
    return after


def test_reserve_release_ship_receive_and_warehouse_boundary():
    with SessionLocal() as db:
        local = get_current_user("warehouse", db)
        admin = get_current_user("admin", db)
        common = dict(user=local, sku_id="sku-a100", ref_id="TRF-SZ-1211")
        stock = dict(**common, warehouse_id=SZ, ref_type="fba_transfer")
        balance = _once(db, inventory.reserve_stock, **stock, qty=5, request_key="reserve")
        assert (balance.available, balance.reserved) == (2, 5)
        with pytest.raises(ValueError, match="request_key"):
            inventory.reserve_stock(db, **stock, qty=4, request_key="reserve")
        _once(db, inventory.release_reserved_stock, **stock, qty=2, request_key="release")
        target = db.get(InventoryBalance, "inv-a100-fba")
        eta = date(2026, 12, 25)
        balance = _once(db, inventory.ship_fba_transfer, **common, from_warehouse_id=SZ,
                        to_warehouse_id=FBA_US, qty=3, request_key="ship", eta=eta)
        assert (balance.on_hand, balance.reserved, balance.available) == (7, 0, 4)
        assert (target.inbound, target.inbound_eta) == (23, eta)
        receive = dict(**common, to_warehouse_id=FBA_US, qty=3, request_key="receive")
        with pytest.raises(PermissionError):
            inventory.receive_fba_transfer(db, **receive)
        receive["user"] = admin
        received = _once(db, inventory.receive_fba_transfer, **receive)
        assert (received.on_hand, received.inbound, received.available) == (25, 20, 21)
        assert db.scalar(select(func.count()).select_from(InventoryTransaction).where(
            InventoryTransaction.ref_id == common["ref_id"])) == 4


def test_inspection_and_stocktake_preserve_non_sellable_stock():
    with SessionLocal() as db:
        common = dict(user=get_current_user("warehouse", db), sku_id="sku-a100", warehouse_id=SZ, ref_id="rma")
        hold = dict(**common, ref_type="return_order", to_sellable_qty=1, to_damaged_qty=1)
        row = _once(db, inventory.release_inspection_hold, **hold, request_key="qc")
        assert (row.on_hand, row.inspection_hold, row.damaged, row.available) == (10, 0, 2, 8)
        with pytest.raises(ValueError):
            inventory.release_inspection_hold(db, **hold, request_key="over")
        with pytest.raises(ValueError):
            inventory.post_stocktake_adjustment(db, **common, variance_qty=-9, request_key="loss")
        row = _once(db, inventory.post_stocktake_adjustment, **common, variance_qty=-8, request_key="count")
        assert (row.available, row.on_hand) == (0, 2)
        assert _once(db, inventory.post_stocktake_adjustment, **common, variance_qty=1, request_key="gain").available == 1


def test_inventory_invalid_operations_have_no_flow_and_no_negative_stock():
    with SessionLocal() as db:
        common = dict(user=get_current_user("warehouse", db), sku_id="sku-a100", ref_id="invalid", request_key="bad")
        for fn, args in [
            (inventory.reserve_stock, dict(ref_type="test", qty=8)),
            (inventory.release_reserved_stock, dict(ref_type="test", qty=1)),
            (inventory.ship_fba_transfer, dict(to_warehouse_id="wh-fba-uk", qty=1)),
            (inventory.post_stocktake_adjustment, dict(variance_qty=-8)),
            (inventory.release_inspection_hold, dict(ref_type="test", to_sellable_qty=1, to_damaged_qty=2)),
        ]:
            key = "from_warehouse_id" if fn == inventory.ship_fba_transfer else "warehouse_id"
            with pytest.raises(PermissionError):
                fn(db, **common, **args, **{key: FBA_US})
            with pytest.raises(ValueError):
                fn(db, **common, **args, **{key: SZ})
        assert db.get(InventoryBalance, "inv-a100-cn").available == 7
        assert db.scalar(select(InventoryTransaction).where(InventoryTransaction.request_key == "bad")) is None


def test_shared_seed_and_repeated_startup():
    with SessionLocal() as db:
        upgrade_demo(db)
        for model, count in [(User, 9), (RolePermission, 9), (HandoffTodo, 18), (SKU, 5), (Supplier, 3),
                             (PurchaseOrder, 3), (InventoryBalance, 6), (SalesOrder, 70), (AdDailyFact, 120),
                             (FinancialTransaction, 271), (SupplierQuote, 5), (AdAutomationRule, 4),
                             (AdCreativeAsset, 3), (OffsiteAdRecord, 3), (ExchangeRateVersion, 3),
                             (SettlementBatch, 2), (CustomerTicket, 3), (ProductReview, 2)]:
            assert db.scalar(select(func.count()).select_from(model)) == count, model
        assert set(db.execute(select(Listing.store_id, Listing.version_label).where(
            Listing.sku_id == "sku-a300"))) == {(US, "v1.0"), (UK, "v1.0")}
        assert set(db.scalars(select(AdCampaign.ad_type))) == {"SP", "SB", "SD"}
        assert db.scalar(select(func.sum(AdKeywordFact.spend)).where(
            AdKeywordFact.orders == 0, AdKeywordFact.clicks >= 10)) == Decimal("152.00")
        assert db.scalar(select(AdKeywordFact.clicks).where(AdKeywordFact.keyword_text == "bamboo desk riser")) == 6
        schedule = json.loads(db.scalar(select(AdDaypartingPolicy.schedule_json)))
        assert len(schedule) == 24 and schedule[5] == 0.6 and schedule[19] == 1.2
        plan = db.scalar(select(FbaShipmentPlan))
        assert plan.status == "draft" and plan.items[0].shipped_qty == 0
        assert db.get(InventoryBalance, "inv-a100-cn").reserved == 0
        assert db.scalar(select(PaymentRequest)).status == "pending_approval"
        assert db.scalar(select(FreightBill.total_amount).where(FreightBill.bill_no == "FRT-US-1206")) == Decimal("85.50")


def test_revoked_permissions_block_manual_and_ai_execution(monkeypatch):
    # Fixed decision day for the Dec 10 seed, including the overdue Dec 15 PO.
    from datetime import date as snapshot_date
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: snapshot_date(2026, 12, 16))
    path = "procurement/purchase-orders/po-2026-003/"
    api("POST", path + "submit", "buyer", {})
    draft = api("POST", "ai/scenarios/smart_replenishment", data=confirmation(client, {"sku_code": "SKU-A100"}))["draft_ref"]
    api("PUT", "system/roles/approver", data={"allowed_actions": ["download"]})
    api("POST", path + "approve", "boss", {}, 403)
    api("POST", f"ai/drafts/{draft['draft_id']}/approve", "boss", {}, 403)
    api("POST", f"ai/drafts/{draft['draft_id']}/approve", "boss", {"approved": True}, 403)
    assert api("GET", "procurement/purchase-orders/po-2026-003")["status"] == "submitted"
    assert api("GET", "ai/drafts", "boss")["items"][0]["status"] == "pending_approval"
    api("PUT", "system/roles/ads_specialist", data={"allowed_modules": ["inventory"]})
    assert not api("POST", "ai/chat", "us_ads", {"question": "广告 ACOS"})["success"]
    api("POST", "ai/scenarios/ad_diagnosis", "us_ads", {}, 403)


def test_admin_home_preference_preserves_permissions():
    before = api("GET", "system/me")
    api("PUT", "system/roles/admin", data={"home_module": "sales"})
    after = api("GET", "system/me")
    assert after["home_module"] == "sales"
    for key in ("allowed_actions", "allowed_modules"):
        assert set(after[key]) == set(before[key])
    api("PUT", "system/roles/admin", data={"home_module": "invalid"}, expected=400)
    api("PUT", "system/roles/admin", "buyer", {"home_module": "inventory"}, 403)


def test_employee_password_trimmed_boundary_on_create_and_reset():
    data = dict(username="boundary", display_name="边界", role="operator")
    api("POST", "system/users", data=dict(data, password="   12345  "), expected=422)
    row = api("POST", "system/users", data=data)
    for bad in ["", "      ", "  12345 ", "a" * 129]:
        api("PATCH", "system/users/" + row["id"], data={"password": bad}, expected=422)
    login("boundary")
    api("PATCH", "system/users/" + row["id"], data={"password": "  abc123  "})
    login("boundary", "abc123")
    assert "abc123" not in str(api("GET", "system/audit-logs"))
