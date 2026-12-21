"""商品域回归。通过 HTTP 验证岗位边界，并独立调用工具以避免网关掩盖越权。"""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai.agents.catalog import tools
from app.ai.registry import agent_registry, tool_registry
from app.core.database import SessionLocal
from app.core.security import get_current_user
from app.main import app
from app.models.entities import AuditLog, HandoffTodo, InventoryBalance, PurchaseOrder, SKU
from app.seed import FBA_UK, UK, US

client = TestClient(app)
DRAFT = {"sku_code": "SKU-A600", "title": "旅行杯", "sale_price": 20,
         "specs": {"box_cm": [12, 10, 10], "weight_g": 150, "material": "钢"}}
QUOTE = {"sku_id": "sku-a100", "supplier_id": "sup-sz-home", "unit_cost": 8.4,
         "moq": 130, "lead_time_days": 12}
LISTING = {"sku_id": "sku-a300", "store_id": US, "msku": "US-A300-NEW",
           "asin": "DEMO-300", "title": "Reflective Leash"}


pytestmark = pytest.mark.usefixtures("fresh_demo_db")


def api(method, path, user="admin", data=None, expected=200):
    response = client.request(method, f"/api/catalog/{path}", headers={"X-Demo-User": user}, json=data)
    assert response.status_code == expected, response.text
    return response.json()


@pytest.mark.parametrize("user", ["us_ops", "us_ads"])
def test_scoped_catalog_and_detail(user):
    items = api("GET", "skus", user)["items"]
    assert {s["sku_code"] for s in items} == {"SKU-A100", "SKU-A200", "SKU-A300", "SKU-A500"}
    detail = api("GET", "skus/SKU-A300", user)
    assert detail == api("GET", "skus/sku-a300", user)
    for sku in [*items, detail]:
        assert sku["currency"] == "USD" and sku["unit_cost"] is None and sku["cost_masked"]
        assert sku["visible_compliance"] == {"US": sku["us_compliance"]}
        assert sku["us_compliance"] and sku["uk_compliance"] is sku["eu_compliance"] is None
    assert not detail["quotes"] and detail["specs"]["weight_g"] == 420
    assert [row["store_id"] for row in detail["listings"]] == [US]
    for path in ("skus/sku-a400", "skus/SKU-A400", "skus/SKU-A400/archive-precheck", "listings/lst-300-uk"):
        api("GET", path, user, expected=403)
    api("GET", "skus/missing", user, expected=404)


def test_full_scope_and_cost_are_separate():
    for user in ("admin", "buyer_li", "boss", "fin_wu"):
        detail = api("GET", "skus/SKU-A300", user)
        assert set(detail["visible_compliance"]) == {"US", "UK", "EU"}
        assert detail["unit_cost"] == 5.1 and not detail["cost_masked"]
        assert len(detail["listings"]) == 2 and detail["quotes"][0]["unit_cost"] == 5.1
    for user in ("wh_wang", "cs_amy"):
        detail = api("GET", "skus/SKU-A400", user)
        assert detail["unit_cost"] is None and detail["quotes"] == []


def test_draft_duplicate_and_atomic_handoff():
    result = api("POST", "skus", "us_ops", DRAFT)
    assert result["status"] == "pending_cost" and result["unit_cost"] is None
    assert result["specs"] == DRAFT["specs"]
    assert result == api("GET", "skus/SKU-A600", "us_ops")
    assert "SKU-A600" in {i["sku_code"] for i in api("GET", "skus", "us_ops")["items"]}
    assert "重码" in api("POST", "skus", "us_ops", DRAFT, 400)["detail"]
    with SessionLocal() as db:
        assert db.get(SKU, result["id"]).unit_cost == 0
        todo = db.scalars(select(HandoffTodo).where(HandoffTodo.ref_id == "SKU-A600")).one()
        assert (todo.target_role, todo.target_module, todo.source_role, todo.source_user_id) == (
            "admin", "catalog", "operator", "u-us-ops")
        assert todo.store_id == US
        assert db.scalar(select(AuditLog).where(AuditLog.resource_id == result["id"]))
    client.patch("/api/system/users/u-us-ops", json={"allowed_store_ids": [UK]}).raise_for_status()
    api("GET", "skus/SKU-A600", "us_ops", expected=403)
    assert "SKU-A600" not in str(api("GET", "skus", "us_ops"))


def test_sku_write_permissions_and_validation():
    for user in ("us_ads", "wh_wang", "fin_wu", "boss", "cs_amy"):
        api("POST", "skus", user, DRAFT, 403)
        api("PATCH", "skus/SKU-A300", user, {"title": "x"}, 403)
        api("POST", "skus/SKU-A300/archive", user, expected=403)
    for cost in (None, 0, -1):
        api("POST", "skus", "buyer_li", {**DRAFT, "unit_cost": cost}, 400)
    api("POST", "skus", "us_ops", {**DRAFT, "currency": "GBP"}, 403)
    for patch in ({"unit_cost": 10}, {"unit_cost": None}, {"uk_compliance": "pass"}):
        api("PATCH", "skus/SKU-A300", "us_ops", patch, 403)
    api("PATCH", "skus/SKU-A400", "us_ops", {"title": "x"}, 403)
    patch = {"title": "加长牵引绳", "sale_price": 21.5, "safety_stock": 0, "moq": 60, "us_compliance": "待复核"}
    row = api("PATCH", "skus/SKU-A300", "us_ops", {**patch, "specs_json": '{"weight_g":500}'})
    assert patch.items() <= row.items()
    assert row["specs"]["weight_g"] == 500 and row["specs"]["box_cm"] == [32, 18, 8]
    assert api("PATCH", "skus/sku-a300", "buyer_li", {"unit_cost": 6})["unit_cost"] == 6


def test_independent_listing_versions_and_readonly_access():
    uk = api("GET", "listings/lst-300-uk")
    us = api("GET", "listings/lst-300-us", "us_ads")
    assert us["specs"]["weight_g"] and "unit_cost" not in us and "FCC" in us["compliance"]
    assert us["version_label"] == uk["version_label"] == "v1.0"
    api("PATCH", "listings/lst-300-us", "us_ads", {"title": "x"}, 403)
    api("PATCH", "listings/lst-300-uk", "us_ops", {"title": "x"}, 403)
    api("PATCH", "listings/lst-300-us", "us_ops", {"store_id": UK, "title": "x"}, 403)
    for i in range(1, 11):
        edited = api("PATCH", "listings/lst-300-us", "us_ops", {"keywords": f"Leash {i}"})
        assert edited["version_label"] == f"v1.{i}" and edited["keywords"] == f"Leash {i}"
    assert api("GET", "listings/lst-300-uk") == uk


def test_listing_creation_store_msku_and_scope():
    api("POST", "listings", "us_ads", LISTING, 403)
    api("POST", "listings", "us_ops", {**LISTING, "store_id": UK}, 403)
    api("POST", "listings", "us_ops", {**LISTING, "sku_id": "sku-a400"}, 403)
    created = api("POST", "listings", "us_ops", LISTING)
    assert created["version_label"] == "v1.0"
    api("POST", "listings", "us_ops", LISTING, 400)
    api("PATCH", "listings/lst-300-us", "us_ops", {"msku": LISTING["msku"]}, 400)
    assert api("GET", "listings/lst-300-us")["version_label"] == "v1.0"
    api("POST", "listings", data={**LISTING, "store_id": UK})


def test_quotes_versions_and_supplier_selection():
    quote = api("POST", "quotes", "buyer_li", QUOTE)
    assert quote["version_no"] == 2 and not quote["is_selected"]
    other = api("POST", "quotes", "buyer_li", {**QUOTE, "supplier_id": "sup-gz-pet"})
    assert other["version_no"] == 1
    for row in (quote, other):
        assert api("POST", f"quotes/{row['id']}/select", "buyer_li")["is_selected"]
    items = api("GET", "quotes?sku_code=SKU-A100", "fin_wu")["items"]
    assert len(items) == 3 and [q["id"] for q in items if q["is_selected"]] == [other["id"]]
    sku = api("GET", "skus/SKU-A100")
    assert (sku["unit_cost"], sku["moq"], sku["default_supplier_id"]) == (8.4, 130, "sup-gz-pet")
    assert api("GET", "skus/SKU-A300")["quotes"][0]["is_selected"]


def test_draft_activated_by_quote_with_audit():
    draft = api("POST", "skus", "us_ops", {**DRAFT, "unit_cost": None})
    quote = api("POST", "quotes", "buyer_li", {**QUOTE, "sku_id": draft["id"]})
    api("POST", f"quotes/{quote['id']}/select", "buyer_li")
    sku = api("GET", "skus/SKU-A600")
    assert sku["status"] == "active" and sku["unit_cost"] == 8.4
    with SessionLocal() as db:
        assert set(db.scalars(select(AuditLog.action).where(AuditLog.resource_id == quote["id"]))) == {
            "catalog.quote_create", "catalog.quote_select"}


def test_quote_guards():
    for user in ("us_ops", "us_ads", "wh_wang", "cs_amy"):
        api("GET", "quotes", user, expected=403)
        api("POST", "quotes", user, {}, 403)
        api("POST", "quotes/missing/select", user, expected=403)
    for user in ("boss", "fin_wu"):
        api("POST", "quotes", user, QUOTE, 403)
        api("POST", "quotes/quote-sku-a100/select", user, expected=403)
    for field in ("unit_cost", "moq", "lead_time_days"):
        api("POST", "quotes", "buyer_li", {**QUOTE, field: 0}, 422)
    api("POST", "quotes", "buyer_li", {**QUOTE, "sku_id": "missing"}, 404)
    for change in ({"supplier_id": "missing"}, {"currency": "GBP"}):
        api("POST", "quotes", "buyer_li", {**QUOTE, **change}, 400)

def test_archive_global_blockers_redacted_even_on_post():
    with SessionLocal() as db:
        db.add(InventoryBalance(id="hidden-bal", sku_id="sku-a300", warehouse_id=FBA_UK, inbound=7))
        db.get(PurchaseOrder, "po-2026-002").warehouse_id = FBA_UK
        db.commit()
    path = "skus/SKU-A300/archive"
    admin = api("GET", path + "-precheck")
    check = api("GET", path + "-precheck", "us_ops")
    assert not check["can_archive"] and len(check["blockers"]) == check["blocker_count"] == admin["blocker_count"]
    assert api("POST", path, "us_ops", expected=400)["detail"] == check
    hidden = [b for b in check["blockers"] if b["restricted"]]
    assert hidden == [{"restricted": True, "summary": "存在未授权站点或仓库的在途/在售依赖，不可归档"}] * 3
    for secret in ("lst-300-uk", "UK-A300-5M", "B0DEMO3002", "hidden-bal", FBA_UK, UK, "PO-20261125-002"):
        assert secret in str(admin) and secret not in str(check)
    assert "lst-300-us" in str(check)
    assert api("GET", "skus/SKU-A300")["status"] == "active"


def test_archive_clean_sku_and_audit():
    row = api("POST", "skus", "buyer_li", {**DRAFT, "unit_cost": 3})
    assert row["status"] == "active"
    check = api("GET", "skus/SKU-A600/archive-precheck")
    assert check["can_archive"] and check["blocker_count"] == 0 and not check["blockers"]
    assert api("POST", f"skus/{row['id']}/archive")["status"] == "archived"
    assert api("GET", "skus/SKU-A600")["status"] == "archived"
    with SessionLocal() as db:
        assert set(db.scalars(select(AuditLog.action).where(AuditLog.resource_id == row["id"]))) == {
            "catalog.sku_create", "catalog.sku_archive"}


def test_pricing_exact_fees_custom_cost_and_compliance():
    body = {"sku_code": "SKU-A100", "target_price": 40, "fulfillment_fee": 0, "head_haul_cost": 0}
    result = api("POST", "pricing-calc", "buyer_li", body)
    assert (result["platform_fee"], result["ad_fee"], result["gross_margin_before_cogs"]) == (6, 10, 24)
    assert (result["unit_cost"], result["contribution_profit"], result["margin_pct"]) == (9.2, 14.8, 37)
    assert not result["cost_masked"] and not result["compliance_risk"] and result["marketplace"] == "US"
    result = api("POST", "pricing-calc", "boss", {**body, "marketplace": "EU", "custom_unit_cost": 8})
    assert result["contribution_profit"] == 16 and result["margin_pct"] == 40
    assert result["compliance_risk"] and "待补齐" in result["compliance_warning"]
    assert api("GET", "skus/SKU-A100")["unit_cost"] == 9.2


def test_pricing_mask_and_guards():
    body = {"sku_code": "SKU-A100", "target_price": 40}
    result = api("POST", "pricing-calc", "us_ops", body)
    assert result["cost_masked"] and result["gross_margin_before_cogs"] == 18.3
    assert result["unit_cost"] is result["contribution_profit"] is result["margin_pct"] is None
    assert result["notice"] == "当前岗位无采购成本权限，采购底价与精确贡献利润已脱敏"
    for change in ({"custom_unit_cost": 0}, {"custom_unit_cost": None}, {"sku_code": "SKU-A400"},
                   {"marketplace": "UK"}):
        api("POST", "pricing-calc", "us_ops", {**body, **change}, 403)
    for change in ({"target_price": 0}, {"est_acos_pct": -1}, {"platform_fee_pct": -1}):
        api("POST", "pricing-calc", "admin", {**body, **change}, 422)


@pytest.mark.parametrize("user", ["us_ops", "us_ads"])
def test_tools_and_agents_selected_sku_and_scope(user, monkeypatch):
    prompts = []

    def fallback(system, prompt, **kwargs):
        prompts.append(prompt)
        return kwargs["fallback_text"], "deterministic-fallback"

    monkeypatch.setattr(tools, "invoke_qwen_text", fallback)
    with SessionLocal() as db:
        actor = get_current_user(user, db)
        items = tool_registry.invoke("get_sku_catalog", db, actor)["items"]
        assert len(items) == 4 and all(i["unit_cost"] is None for i in items)
        assert "SKU-A400" not in json.dumps(items) and "GBP" not in json.dumps(items)
        with pytest.raises(PermissionError):
            tool_registry.invoke("get_sku_catalog", db, actor, sku_code="SKU-A400")
        for scenario in ("product_enrichment", "listing_optimization"):
            with pytest.raises(PermissionError):
                agent_registry.get(scenario).handler(db, actor, {"sku_code": "SKU-A400"})
            response = client.post(f"/api/ai/scenarios/{scenario}", headers={"X-Demo-User": user},
                                   json={"sku_code": "SKU-A300", "store_id": US})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["success"] and result["findings"][0]["sku_code"] == "SKU-A300"
            assert "SKU-A300" in result["summary"] and "SKU-A100" not in response.text
            assert "B0DEMO3002" not in response.text
    assert len(prompts) == 2 and "'unit_cost': None" in prompts[0]
    assert all("SKU-A300" in p and "B0DEMO3002" not in p and "5.1" not in p for p in prompts)


def test_sku_barcode_crud_and_duplicate_guard():
    items = {s["sku_code"]: s for s in api("GET", "skus", "admin")["items"]}
    assert items["SKU-A100"]["barcode"] == "EAN-6900001001001"
    assert items["SKU-A400"]["barcode"] == "EAN-6900001004004"

    # Draft SKU created by scoped operator preserves both barcode and draft visibility
    created = api("POST", "skus", "us_ops", {**DRAFT, "barcode": " ean-6900001006006 "})
    assert created["status"] == "pending_cost" and created["barcode"] == "EAN-6900001006006"
    assert api("GET", "skus/SKU-A600", "us_ops")["barcode"] == "EAN-6900001006006"

    # Global duplicate check rejects both same-scope and out-of-scope barcodes without leaking SKU codes
    dup_same = api("POST", "skus", "us_ops", {**DRAFT, "sku_code": "SKU-A601", "barcode": "EAN-6900001006006"}, 400)
    assert "条码重复" in dup_same["detail"]
    dup_hidden = api("POST", "skus", "us_ops", {**DRAFT, "sku_code": "SKU-A602", "barcode": "ean-6900001004004"}, 400)
    assert "条码重复" in dup_hidden["detail"] and "SKU-A400" not in dup_hidden["detail"]

    # Updating own barcode is allowed; colliding with another SKU fails; clearing sets None
    assert api("PATCH", "skus/SKU-A600", "us_ops", {"barcode": "ean-6900001006006"})["barcode"] == "EAN-6900001006006"
    assert "条码重复" in api("PATCH", "skus/SKU-A600", "us_ops", {"barcode": "EAN-6900001001001"}, 400)["detail"]
    assert api("PATCH", "skus/SKU-A600", "us_ops", {"barcode": "EAN-6900001006099"})["barcode"] == "EAN-6900001006099"
    assert api("PATCH", "skus/SKU-A600", "us_ops", {"barcode": ""})["barcode"] is None

    # Multiple SKUs without a barcode are allowed
    blank = api("POST", "skus", "us_ops", {**DRAFT, "sku_code": "SKU-A603"})
    assert blank["barcode"] is None
