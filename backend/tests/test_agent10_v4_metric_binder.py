"""Single-SKU binding with an isolated catalog, real grants, and no model or business reads."""
from dataclasses import replace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.copilot.intent_ir import IntentIR
from app.ai.copilot.ir_metric_binder import BoundMetricQuery, bind_metric_ir
from app.ai.copilot.metrics import metric_plan
from app.ai.runtime.audit import tool_tracker_scope
from app.core.security import UserContext
from app.models.entities import Listing, Platform, Product, SKU, Store, Warehouse


US, UK = "store-amz-us", "store-amz-uk"
WEST, BRITAIN = "wh-fba-us", "wh-fba-uk"
USER = UserContext("ops", "ops", "运营", "ops", (US, UK), (WEST, BRITAIN),
                   allowed_modules=("catalog", "sales", "ads"))
US_OPS = replace(USER, role="us_ops", allowed_store_ids=(US,), allowed_warehouse_ids=(WEST,))


@pytest.fixture(autouse=True)
def no_business_tools():
    with tool_tracker_scope() as tracker:
        yield
        assert tracker.total_calls == 0


@pytest.fixture
def catalog():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        models = (Platform, Store, Warehouse, Product, SKU, Listing)
        SKU.metadata.create_all(engine, tables=[model.__table__ for model in models])
        with Session(engine) as db:
            db.add(Platform(id="amz", code="AMZ", name="Amazon"))
            for sid, site, currency, wid, warehouse, code, title in [
                (US, "US", "USD", WEST, "FBA-US-ONT8", "A100", "桌面双层金属收纳架"),
                (UK, "UK", "GBP", BRITAIN, "FBA-UK-BHX4", "A400", "旅行收纳袋"),
            ]:
                db.add(Store(id=sid, platform_id="amz", store_code=site, store_name=site,
                             marketplace=site, currency=currency))
                db.add(Warehouse(id=wid, name=warehouse, code=warehouse, warehouse_type="fba_" + site.lower()))
                db.add(Product(id=code, code=code, name=title, category="收纳"))
                db.add(SKU(id=code, sku_code="SKU-" + code, product_id=code, title=title,
                           currency=currency, unit_cost=2, sale_price=8))
                db.add(Listing(id=code, store_id=sid, sku_id=code, asin=code, msku=code, title=title))
            db.flush()
            yield db
    finally:
        engine.dispose()


def _bind(db, question, *, domain="sales", user=USER, params=None, **fields):
    ir = IntentIR(**{"task_kind": "fact_query", "domains": [domain], **fields})
    bound = bind_metric_ir(db, user, ir, question=question, params=params or {})
    if bound.status == "ready":
        assert bound.question == question and not bound.clarify_message
    else:
        assert bound == BoundMetricQuery(bound.status, clarify_message=bound.clarify_message)
    return bound


@pytest.mark.parametrize("days", [7, 14, None])
def test_ads_explicit_store_and_optional_window(catalog, days):
    question = "美国站 SKU-A100 广告花费" if days is None else f"美国站 SKU-A100 近{days}天广告花费"
    bound = _bind(catalog, question, domain="ads", sku_codes=["a100"], sites=["US"], sales_window_days=days)
    assert (bound.status, bound.domain, bound.tool) == ("ready", "ads", "get_ad_metrics")
    assert (bound.store_id, bound.sku_code, bound.sales_window_days) == (US, "SKU-A100", days)
    assert bound.sources["sku_code"] == bound.sources["store_id"] == "ir"
    assert bound.sources.get("sales_window_days") == ("ir" if days else None)


@pytest.mark.parametrize("ad_type,campaign", [("SB", "cmp-sb-100"), ("SP", "cmp-a100")])
def test_ads_preserve_campaign_type_and_attribution_separately(catalog, ad_type, campaign):
    question = f"美站 SKU-A100 近 14 天 {ad_type} 活动 {campaign} 的 ACOS，7 天点击"
    bound = _bind(catalog, question, domain="ads")
    assert bound.status == "ready" and bound.sales_window_days == 14
    assert bound.sources == dict(sku_code="question", store_id="question", sales_window_days="question")
    plan = metric_plan(catalog, USER, bound.question, bound.domain, bound.sku_code, {bound.store_id},
                       bound.sales_window_days, {})
    assert (plan.ad_type, plan.campaign_id, plan.attribution_window, plan.days) == (ad_type, campaign, "7d_click", 14)


def test_sales_can_retain_all_authorized_stores(catalog):
    scoped = _bind(catalog, "美国站 A100 最近十四天销量", sites=["US"], sku_codes=["SKU-A100"],
                   params={"sales_window_days": 14})
    assert (scoped.status, scoped.domain, scoped.tool) == ("ready", "sales", "get_sku_sales_metrics")
    assert scoped.store_id == US and scoped.sales_window_days == 14
    assert scoped.sources["sales_window_days"] == "page"
    unscoped = _bind(catalog, "最近七天销量", params={"sku_code": "a100"})
    assert unscoped.status == "ready" and unscoped.sku_code == "SKU-A100" and unscoped.store_id is None
    assert unscoped.sources == dict(sku_code="page", sales_window_days="question")
    default = _bind(catalog, "A100 销量")
    assert default.status == "ready" and default.store_id is None and default.sales_window_days is None


@pytest.mark.parametrize("days", [1, 30])
@pytest.mark.parametrize("domain", ["sales", "ads"])
def test_inclusive_window_limits_and_matching_page_locks(catalog, domain, days):
    params = {"sku_code": "A100", "store_id": US, "sales_window_days": days}
    bound = _bind(catalog, f"美站 A100 近{days}天指标", domain=domain, sku_codes=["SKU-A100"],
                  sites=["US"], sales_window_days=days, params=params)
    assert bound.status == "ready" and bound.sales_window_days == days
    assert bound.sources == dict(sku_code="page", store_id="page", sales_window_days="page")


def test_name_resolution_and_page_selection(catalog):
    bound = _bind(catalog, "桌面双层金属收纳架销量", product_names=["桌面双层金属收纳架"], params={"store_id": US})
    assert (bound.status, bound.sku_code, bound.store_id) == ("ready", "SKU-A100", US)
    assert bound.sources == dict(sku_code="ir", store_id="page")
    assert _bind(catalog, "收纳的销量", product_names=["收纳"]).status == "clarify"
    assert _bind(catalog, "A999 销量").status == "clarify"


@pytest.mark.parametrize("question,fields,hint", [
    ("A100 近45天销量", {}, "销量查询"),
    ("A100 美国站广告花费", dict(domain="ads", sales_window_days=45), "广告查询"),
    ("A100 近7天销量", dict(params={"sales_window_days": 14}), "一致"),
    ("A100 销量", dict(sales_window_days=7, params={"sales_window_days": 14}), "一致"),
    ("A100 最近七天销量", dict(sales_window_days=14), "一致"),
    ("A100 近7天及近14天销量", {}, "一致"),
    ("A100 销量", dict(params={"sales_window_days": True}), "整数"),
    ("A100 销量", dict(params={"sales_window_days": "7"}), "整数"),
    ("英国站 A100 广告", dict(domain="ads"), "刊登"),
    ("美站 A100 销量", dict(sites=["UK"]), "不一致"),
    ("美国站和英国站 A100 销量", {}, "不一致"),
    ("A100 销量", dict(params={"sku_code": "A400"}), "不一致"),
    ("A100 美西仓销量", {}, "不支持按仓库"),
    ("A100 美国站广告", dict(domain="ads", warehouses=["美西仓"]), "不支持按仓库"),
    ("A100 美国站广告", dict(domain="ads", warehouses=["未知仓"]), "不支持按仓库"),
    ("A100 销量", dict(params={"warehouse_id": WEST}), "不支持按仓库"),
    ("A100 近14天广告", dict(domain="ads"), "请同时指定店铺和 SKU"),
])
def test_clarification_has_no_executable_fields(catalog, question, fields, hint):
    result = _bind(catalog, question, **fields)
    assert result.status == "clarify" and hint in result.clarify_message


def test_write_and_ambiguity_guards_before_permissions():
    result = _bind(None, "修改广告预算", user=None, domain="ads", task_kind="chat", is_write_request=True)
    assert result == BoundMetricQuery("clarify", clarify_message="此入口仅支持只读查询，未执行任何写入或变更。")
    result = _bind(None, "A100 销量", user=None, ambiguities=["untrusted model text"])
    assert result == BoundMetricQuery("clarify", clarify_message="请明确查询的商品、店铺和统计周期。")


@pytest.mark.parametrize("domain", ["sales", "ads"])
def test_scope_denials_beat_conflicts_and_unsupported_warehouse(catalog, domain):
    with pytest.raises(PermissionError):
        _bind(None, "英国站 A400 指标", domain=domain, user=US_OPS, sites=["US"], params={"store_id": US})
    with pytest.raises(PermissionError):
        _bind(None, "A100 指标", domain=domain, user=US_OPS, sites=["UK"], params={"store_id": US})
    with pytest.raises(PermissionError):
        _bind(None, "美西仓 A100 指标", domain=domain, user=US_OPS, sites=["US"], params={"store_id": UK})
    with pytest.raises(PermissionError):
        _bind(None, "A100 指标", domain=domain, user=US_OPS, sites=["US"], params={"warehouse_id": BRITAIN})
    with pytest.raises(PermissionError):
        _bind(catalog, "A100 指标", domain=domain, user=US_OPS, warehouses=["未知仓", "英国仓"])
    with pytest.raises(PermissionError):
        _bind(None, "BHX4 A100 指标", domain=domain, user=US_OPS, params={"warehouse_id": WEST})
    with pytest.raises(PermissionError):
        _bind(catalog, "A400 指标", domain=domain, user=US_OPS)


def test_ads_denies_role_module_and_empty_grants():
    with pytest.raises(PermissionError, match="当前岗位无权查看广告金额"):
        _bind(None, "A100 美国站广告", domain="ads", user=replace(USER, role="warehouse"))
    with pytest.raises(PermissionError, match="ads"):
        _bind(None, "A100 美国站广告", domain="ads", user=replace(USER, allowed_modules=("sales",)))
    with pytest.raises(PermissionError, match="授权店铺"):
        _bind(None, "A100 广告", domain="ads", user=replace(USER, allowed_store_ids=()))


@pytest.mark.parametrize("fields", [
    dict(task_kind="method_policy"), dict(task_kind="hypothetical_calc"), dict(task_kind="chat"),
    dict(task_kind="followup"), dict(task_kind="diagnostic"), dict(domains=[]), dict(domains=["stock"]),
    dict(domains=["sales", "ads"]), dict(has_condition=True), dict(condition_threshold_days=0),
    dict(needs_decision_review=True), dict(assumptions=["假设"]), dict(params={"query_mode": "nl2sql"}),
    dict(group_by=["sku"]), dict(top_n=3), dict(sort_dir="asc"), dict(agg="sum"), dict(singular_extreme=True),
    dict(filters=[dict(field="quantity", op=">", value=10)]),
    dict(sku_codes=["A100", "A400"]), dict(product_names=["收纳架", "旅行收纳袋"]),
])
def test_other_ir_paths_fall_back_without_reading_or_authorizing(fields):
    assert _bind(None, "A100 销量", user=None, **fields) == BoundMetricQuery("fallback")


@pytest.mark.parametrize("question", [
    "A100 和 A400 广告", "广告指标口径", "广告流程手册", "ACOS 怎么算", "广告关键词", "广告搜索词",
    "广告没出单", "广告零转化", "是否加投", "加预算建议", "广告走势", "销量环比", "销量对比",
    "昨天广告花费", "2026-12-01 的广告", "本月销量", "每天广告花费", "广告与贡献利润", "广告和库存",
])
def test_special_requests_fall_back_before_catalog_access(question):
    assert _bind(None, question, user=None, domain="ads") == BoundMetricQuery("fallback")


def test_overview_and_unscoped_default_ads_remain_on_existing_paths(catalog):
    for domain in ("ads", "sales"):
        assert _bind(None, "美国站概览", domain=domain) == BoundMetricQuery("fallback")
    for window in (None, 7):
        assert _bind(catalog, "A100 广告", domain="ads", sales_window_days=window) == BoundMetricQuery("fallback")
