"""V4 slice 1. Real IR and registry, with a per-test in-memory catalog and no model."""
from dataclasses import replace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.copilot.intent_ir import IntentIR
from app.ai.copilot.ir_binder import BoundRestockOrStock, bind_stock_or_restock_ir
from app.ai.copilot.restock_guard import validate_restock_constraints
from app.ai.registry import tool_registry
from app.ai.runtime.audit import tool_tracker_scope
from app.ai.schemas import AIScenarioResponse, StockMetric
from app.core.security import UserContext
from app.models.entities import Listing, Platform, Product, SKU, Store, Warehouse


US, UK = "store-amz-us", "store-amz-uk"
WEST, BRITAIN, LOCAL = "wh-fba-us", "wh-fba-uk", "wh-sz-cn"
BUYER = UserContext("buyer", "buyer", "采购", "buyer", (US, UK), (WEST, BRITAIN, LOCAL),
                    allowed_modules=("inventory", "procurement", "catalog"))
RESTOCK = "get_replenishment_calculation"
STOCK = "get_sku_inventory"


@pytest.fixture(autouse=True)
def no_business_tools():
    with tool_tracker_scope() as tracker:
        yield
        assert tracker.total_calls == 0


@pytest.fixture
def catalog():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        tables = (Platform, Store, Product, SKU, Listing, Warehouse)
        SKU.metadata.create_all(engine, tables=[model.__table__ for model in tables])
        with Session(engine) as db:
            db.add(Platform(id="amz", code="AMZ", name="Amazon"))
            for sid, market, currency in [(US, "US", "USD"), (UK, "UK", "GBP")]:
                db.add(Store(id=sid, platform_id="amz", store_code=market, store_name=market,
                             marketplace=market, currency=currency))
            for wid, code, kind in [(WEST, "FBA-US-ONT8", "fba_us"), (BRITAIN, "FBA-UK-BHX4", "fba_uk"),
                                    (LOCAL, "SZ-CN", "local_cn")]:
                db.add(Warehouse(id=wid, code=code, name=code, warehouse_type=kind))
            for code, title, stores in [
                ("A100", "桌面双层金属收纳架", [US]), ("A200", "木质收纳架", [US]),
                ("A300", "宠物牵引绳", [US, UK]), ("A400", "旅行收纳袋", [UK]),
            ]:
                db.add(Product(id=code, code=code, name=title, category="商品"))
                db.add(SKU(id=code, sku_code=f"SKU-{code}", product_id=code, title=title,
                           unit_cost=2, sale_price=10, currency="USD"))
                for sid in stores:
                    db.add(Listing(id=f"{code}-{sid}", store_id=sid, sku_id=code,
                                   asin=code, msku=code, title=title))
            db.flush()
            yield db
    finally:
        engine.dispose()


def _bind(db, domain="stock", *, user=BUYER, question="查询库存", params=None, turns=None, **fields):
    ir = IntentIR(**{"task_kind": "fact_query", "domains": [domain], "sku_codes": ["A100"], **fields})
    return bind_stock_or_restock_ir(db, user, ir, question=question, params=params or {}, turns=turns or [])


@pytest.mark.parametrize("window,target", [(None, None), (7, 30), (7, None), (None, 30)])
def test_restock_binds_explicit_parameters_only(catalog, window, target):
    bound = _bind(catalog, "restock", sites=["US"], warehouses=["美西仓"],
                  sales_window_days=window, target_cover_days=target, question="A100 美西仓测算补货")
    assert bound.status == "ready" and bound.tool == RESTOCK
    assert (bound.sku_code, bound.store_id, bound.warehouse_id) == ("SKU-A100", US, WEST)
    assert (bound.sales_window_days, bound.target_cover_days) == (window, target)
    assert bound.stock_metric is None and bound.sources["warehouse_id"] == "ir"


@pytest.mark.parametrize("fields,reason", [
    ({"sales_window_days": 14}, "固定按近 7 天销量"),
    ({"target_cover_days": 14}, "仅支持目标覆盖 30 天"),
    ({"target_cover_days": 45}, "仅支持目标覆盖 30 天"),
    ({"sku_codes": []}, "SKU"),
])
def test_restock_clarifies_without_executable_arguments(catalog, fields, reason):
    bound = _bind(catalog, "restock", **fields)
    assert reason in bound.clarify_message
    assert bound == BoundRestockOrStock("clarify", clarify_message=bound.clarify_message)


@pytest.mark.parametrize("days", [7, 14, 30])
def test_coverage_uses_registry_and_page_scope(catalog, days):
    bound = _bind(catalog, sku_codes=[], params={"sku_code": "a100", "store_id": US},
                  warehouses=["FBA-US-ONT8"], stock_metric="coverage_days", sales_window_days=days)
    assert bound.status == "ready" and bound.tool == STOCK
    assert bound.stock_metric is StockMetric.COVERAGE_DAYS and bound.sales_window_days == days
    assert bound.sources == dict(sku_code="page", store_id="page", warehouse_id="ir",
                                 stock_metric="ir", sales_window_days="ir")


def test_unsupported_stock_window_uses_registry_message(catalog):
    with pytest.raises(ValueError) as error:
        tool_registry.validate_parameters(STOCK, metric="coverage_days", sales_window_days=21)
    bound = _bind(catalog, stock_metric="coverage_days", sales_window_days=21)
    assert bound == BoundRestockOrStock("clarify", clarify_message=str(error.value))


@pytest.mark.parametrize("metric", list(StockMetric))
def test_page_metric_binds_as_enum_and_keeps_its_source(catalog, metric):
    bound = _bind(catalog, params={"active_metric": metric.value})
    assert bound.status == "ready" and bound.stock_metric is metric
    assert bound.sources["stock_metric"] == "page"


@pytest.mark.parametrize("fields", [
    {"task_kind": "method_policy"}, {"task_kind": "hypothetical_calc"}, {"task_kind": "chat"},
    {"task_kind": "diagnostic"}, {"has_condition": True}, {"condition_threshold_days": 7},
    {"domains": ["stock", "ads"]}, {"domains": ["profit"]}, {"domains": []},
    {"sku_codes": ["A100", "A200"]}, {"group_by": ["warehouse"]}, {"top_n": 2},
    {"filters": [{"field": "damaged", "op": ">=", "value": 2}]},
])
def test_non_slice_paths_do_not_read_catalog_or_require_modules(fields):
    assert _bind(None, user=None, **fields) == BoundRestockOrStock("fallback")


def test_write_and_ambiguous_intents_never_return_executable_arguments():
    write = _bind(None, "restock", user=None, is_write_request=True, has_condition=True)
    assert write.status == "clarify" and "只读" in write.clarify_message and write.tool is None
    ambiguous = _bind(None, user=None, ambiguities=["untrusted model text"])
    assert ambiguous.status == "clarify" and "untrusted" not in ambiguous.clarify_message
    assert not ambiguous.sources and ambiguous.sku_code is None
    assert _bind(None, user=None, domains=[], ambiguities=["缺少查询对象"]).status == "clarify"


def test_restock_role_and_name_lookup_permissions_are_not_clarifications():
    with pytest.raises(PermissionError):
        _bind(None, "restock", user=replace(BUYER, role="warehouse"))
    with pytest.raises(PermissionError):
        _bind(None, user=replace(BUYER, allowed_modules=("inventory",)),
              sku_codes=[], product_names=["桌面双层金属收纳架"])


@pytest.mark.parametrize("domain", ["restock", "stock"])
def test_access_denials_propagate_even_on_conflicting_scope(catalog, domain):
    with pytest.raises(PermissionError):
        _bind(None, domain, user=replace(BUYER, allowed_modules=()))
    restricted = replace(BUYER, allowed_store_ids=(US,), allowed_warehouse_ids=(WEST,))
    with pytest.raises(PermissionError):
        _bind(None, domain, user=restricted, sites=["UK"], params={"store_id": US})
    with pytest.raises(PermissionError):
        _bind(None, domain, user=restricted, warehouses=["英国仓"])
    with pytest.raises(PermissionError):
        _bind(None, domain, user=restricted, params={"warehouse_id": LOCAL})
    with pytest.raises(PermissionError):
        _bind(catalog, domain, user=restricted, sku_codes=["A400"])
    with pytest.raises(PermissionError):
        _bind(catalog, domain, user=restricted, sites=["UK"], sku_codes=["A300"])


@pytest.mark.parametrize("params,fields", [
    ({"sku_code": "SKU-A200"}, {}), ({"store_id": US}, {"sites": ["UK"]}),
    ({"warehouse_id": WEST}, {"warehouses": ["深圳仓"]}),
    ({"active_metric": "inbound"}, {"stock_metric": "available"}),
    ({"sales_window_days": 30}, {"stock_metric": "coverage_days", "sales_window_days": 14}),
])
def test_page_and_ir_conflict_is_not_an_executable_plan(params, fields):
    bound = _bind(None, params=params, **fields)
    assert bound.status == "clarify" and bound.tool is None and not bound.sources


def test_authorized_name_must_be_unique_and_agree_with_page(catalog):
    bound = _bind(catalog, sku_codes=[], product_names=["桌面双层金属收纳架"], sites=["US"])
    assert bound.status == "ready" and bound.sku_code == "SKU-A100"
    assert bound.stock_metric is StockMetric.AVAILABLE and bound.sources["sku_code"] == "ir"
    for name in ("收纳架", "不存在的商品"):
        assert _bind(catalog, sku_codes=[], product_names=[name]).status == "clarify"
    assert _bind(catalog, sku_codes=[], product_names=["桌面双层金属收纳架"],
                 params={"sku_code": "A200"}).status == "clarify"


@pytest.mark.parametrize("fields", [
    {"sku_codes": ["A999"]}, {"sites": ["UK"]}, {"sites": ["US"], "warehouses": ["英国仓"]},
    {"warehouses": ["英国仓"]}, {"warehouses": ["OLD-ONT8"]}, {"warehouses": ["深圳仓", "美西仓"]},
])
def test_catalog_and_warehouse_mismatch_never_broadens_scope(catalog, fields):
    assert _bind(catalog, **fields).status == "clarify"


def test_do_not_pick_first_serving_warehouse(catalog):
    catalog.add(Warehouse(id="second", code="SECOND", name="另一美仓", warehouse_type="fba_us"))
    catalog.flush()
    assert _bind(catalog, sites=["US"]).status == "ready"  # Second warehouse not granted.
    user = replace(BUYER, allowed_warehouse_ids=(*BUYER.allowed_warehouse_ids, "second"))
    bound = _bind(catalog, user=user, sites=["US"])
    assert bound.status == "clarify" and "多个海外" in bound.clarify_message
    assert _bind(catalog, user=user, sites=["US"], warehouses=["美西仓"]).warehouse_id == WEST
    with pytest.raises(PermissionError):
        _bind(catalog, user=replace(BUYER, allowed_warehouse_ids=(BRITAIN,)), sites=["US"])


def _turn():
    item = dict(module="inventory", tab="balances", ref_id="SKU-A300", title="库存", store_id=US,
                warehouse_code="FBA-US-ONT8", stock=dict(
                    product="牵引绳", warehouse="美西仓", local=False, available=5, inbound=0,
                    eta=None, cover=5, risk="ok", outlook="", sales_through="2026-12-10",
                    business_day="2026-12-11", window=14, active_metric="coverage_days", window_source="question",
                ))
    result = AIScenarioResponse(scenario="global_copilot", agent_id="Agent 10", owner="core",
                                route="erp_cross_domain", answer_status="answered", summary="历史结果",
                                trace_id="prior", data_as_of="2026-12-11",
                                record_list={"heading": "库存", "items": [item]})
    return dict(question="SKU-A300 美西仓按近14天销量还能卖几天", result=result, session_id="same")


def test_followup_inherits_references_and_drops_previous_warehouse_on_site_change(catalog):
    args = dict(task_kind="followup", sku_codes=[], params={"session_id": "same"}, turns=[_turn()])
    same = _bind(catalog, question="它还够卖几天？", **args)
    assert same.status == "ready" and same.warehouse_id == WEST
    echoed = _bind(catalog, question="它还够卖几天？", **{**args, "sku_codes": ["A300"]})
    assert echoed == same
    mismatch = _bind(catalog, question="它还够卖几天？", **{**args, "sku_codes": ["A100"]})
    assert mismatch.status == "clarify" and mismatch.tool is None
    changed = _bind(catalog, question="换英国呢？", sites=["UK"], **args)
    assert changed.status == "ready" and changed.sku_code == "SKU-A300"
    assert changed.store_id == UK and changed.warehouse_id is None
    assert changed.stock_metric is StockMetric.COVERAGE_DAYS and changed.sales_window_days == 14
    assert changed.sources == dict(sku_code="previous_turn", stock_metric="previous_turn",
                                   sales_window_days="previous_turn", store_id="ir")
    with pytest.raises(PermissionError):
        _bind(catalog, question="它还够卖几天？", user=replace(BUYER, allowed_warehouse_ids=(BRITAIN,)), **args)
    for turn in (dict(_turn(), session_id="other"), dict(_turn(), scope="changed")):
        assert _bind(None, question="它还够卖几天？", **{**args, "turns": [turn]}).status == "clarify"
    assert _bind(None, "restock", question="那测算补货呢？", **args).status == "clarify"


@pytest.mark.parametrize("quote,clause,parameters,expected", [
    ("", "测算补货", {}, None),
    ("按近7天销量", "测算补货，目标是30天", {"sales_window_days": 7, "target_cover_days": 30}, 30),
    ("目标覆盖30天", "测算补货，目标是30天", {"target_cover_days": 30}, 30),
])
def test_legacy_restock_valid_inputs_preserve_optional_target(quote, clause, parameters, expected):
    tool_registry.validate_parameters(RESTOCK, **parameters)
    assert validate_restock_constraints(quote=quote, clause=clause) == expected


@pytest.mark.parametrize("quote,clause,parameters,reason", [
    ("测算补货", "按14天销量测算补货", {"sales_window_days": 14}, "固定按近 7 天销量"),
    ("测算补货", "目标是45天", {"target_cover_days": 45}, "仅支持目标覆盖 30 天"),
    ("测算补货", "补到能卖半个月", {"unparseable_target": True}, "请明确补货测算的目标覆盖天数"),
    ("按近7天销量", "按近14天销量", {"sales_window_days": 7, "extra_windows": (14,)}, "冲突的销量窗口"),
    ("目标是30天", "目标是14天", {"target_cover_days": 30, "extra_targets": (14,)}, "冲突的目标覆盖天数"),
])
def test_legacy_restock_errors_equal_registry_errors(quote, clause, parameters, reason):
    with pytest.raises(ValueError, match=reason) as contract:
        tool_registry.validate_parameters(RESTOCK, **parameters)
    with pytest.raises(ValueError) as legacy:
        validate_restock_constraints(quote=quote, clause=clause)
    assert str(legacy.value) == str(contract.value)
