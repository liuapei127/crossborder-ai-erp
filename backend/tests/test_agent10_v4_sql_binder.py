"""Deterministic SQL binding against a metadata-only catalog. No business data, prompts or calls."""
from dataclasses import replace

import pytest
from sqlalchemy import column, create_engine, table
from sqlalchemy.orm import Session

from app.ai.copilot.intent_ir import IntentIR
from app.ai.copilot.ir_sql_binder import BoundSqlQuery, bind_sql_ir
from app.ai.copilot.sql_compiler import compile_query
from app.ai.copilot.sql_views import ADS, FINANCE, INVENTORY, SALES, DIMENSIONS
from app.ai.runtime.audit import tool_tracker_scope
from app.ai.runtime.goals import validate_sql_against_goal
from app.core.security import UserContext
from app.models.entities import Listing, Platform, Product, SKU, Store, Warehouse


US, UK, WEST, BRITAIN = "store-amz-us", "store-amz-uk", "wh-fba-us", "wh-fba-uk"
USER = UserContext("fin", "fin", "财务", "finance", (US, UK), (WEST, BRITAIN),
                   allowed_modules=("sales", "ads", "finance", "inventory", "catalog"))
OPS = replace(USER, role="us_ops", allowed_store_ids=(US,), allowed_warehouse_ids=(WEST,))
VIEWS = {"sales": SALES, "ads": ADS, "stock": INVENTORY, "profit": FINANCE}


@pytest.fixture(autouse=True)
def no_tool_invocations():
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
            for sid, market, currency, wid, warehouse, code, title in [
                (US, "US", "USD", WEST, "FBA-US-ONT8", "A100", "桌面双层金属收纳架"),
                (UK, "UK", "GBP", BRITAIN, "FBA-UK-BHX4", "A400", "旅行收纳袋"),
            ]:
                db.add(Store(id=sid, platform_id="amz", store_code=market, store_name=market,
                             marketplace=market, currency=currency))
                db.add(Warehouse(id=wid, code=warehouse, name=warehouse, warehouse_type="fba_" + market.lower()))
                db.add(Product(id=code, code=code, name=title, category="收纳"))
                db.add(SKU(id=code, sku_code="SKU-" + code, product_id=code, title=title,
                           unit_cost=2, sale_price=8, currency=currency))
                db.add(Listing(id=code, store_id=sid, sku_id=code, asin=code, msku=code, title=title))
            db.flush()
            yield db
    finally:
        engine.dispose()


def _bind(question, *, db=None, user=USER, params=None, **fields):
    ir = IntentIR(**{"task_kind": "fact_query", "domains": ["sales"], "sql_metrics": ["quantity"], **fields})
    result = bind_sql_ir(db, user, ir, question=question, params=params or {})
    if result.status == "ready":
        view = VIEWS[ir.domains[0]]
        assert result.view_name == view.name and result.question == question
        source = table(view.name, *(column(key) for key in (*view.dimensions, *view.measures)))
        _, labels, canonical = compile_query(result.logical_sql, view, source)
        assert all(DIMENSIONS[key] in labels for key in view.required)
        ok, reasons = validate_sql_against_goal(question, canonical, view_name=view.name, ir=ir)
        assert ok, reasons
    else:
        assert result == BoundSqlQuery(result.status, clarify_message=result.clarify_message)
    return result


def test_sales_top_three_and_explicit_scope():
    bound = _bind("美国站最近七天销量前三名", sites=["US"], sales_window_days=7, group_by=["sku"], top_n=3)
    assert bound.logical_sql == "SELECT sku, SUM(quantity) FROM sales GROUP BY sku ORDER BY SUM(quantity) DESC LIMIT 3"
    assert (bound.store_id, bound.sales_window_days) == (US, 7)
    assert bound.sources == {"store_id": "ir", "sales_window_days": "ir"}


@pytest.mark.parametrize("question,fields,sql", [
    ("按仓库统计平均可用库存", dict(group_by=["warehouse"], agg="avg"),
     "SELECT warehouse, AVG(available) FROM inventory GROUP BY warehouse"),
    ("按仓库和SKU汇总可用库存和在途量", dict(group_by=["warehouse", "sku", "warehouse"],
                                  sql_metrics=["available", "inbound", "available"]),
     "SELECT warehouse, sku, SUM(available), SUM(inbound) FROM inventory GROUP BY warehouse, sku"),
    ("哪些SKU可用库存低于20件？", dict(group_by=["sku"], filters=[dict(field="available", op="<", value=20.0)]),
     "SELECT sku, SUM(available) FROM inventory GROUP BY sku HAVING SUM(available) < 20"),
    ("按仓库统计最少可用库存，升序", dict(group_by=["warehouse"], agg="min", sort_dir="asc"),
     "SELECT warehouse, MIN(available) FROM inventory GROUP BY warehouse ORDER BY MIN(available) ASC"),
    ("按仓库统计最高可用库存", dict(group_by=["warehouse"], agg="max"),
     "SELECT warehouse, MAX(available) FROM inventory GROUP BY warehouse"),
])
def test_inventory_aggregate_cases(question, fields, sql):
    bound = _bind(question, domains=["stock"], **{"sql_metrics": ["available"], **fields})
    assert bound.logical_sql == sql


def test_ad_top_five_retains_mandatory_partitions_and_page_window():
    bound = _bind("美国站近7天广告花费前5名SKU", domains=["ads"], sql_metrics=["spend"],
                  sites=["US"], group_by=["sku"], params={"sales_window_days": 7}, top_n=5)
    assert bound.logical_sql == "SELECT sku, SUM(spend) FROM ads GROUP BY sku ORDER BY SUM(spend) DESC LIMIT 5"
    assert (bound.store_id, bound.sales_window_days) == (US, 7)
    assert bound.sources["sales_window_days"] == "page"


def test_finance_singular_extreme_and_precise_numeric_filters():
    bound = _bind("哪个店铺贡献利润最高", domains=["profit"], sql_metrics=["profit"],
                  group_by=["store"], singular_extreme=True)
    assert bound.logical_sql == "SELECT store, SUM(profit) FROM finance GROUP BY store ORDER BY SUM(profit) DESC LIMIT 1"
    filtered = _bind("按SKU统计贡献利润和退款金额，利润至少负10.5且退款不超过2", domains=["profit"],
                     sql_metrics=["profit", "refund"], group_by=["sku"], filter_logic="and",
                     filters=[dict(field="profit", op=">=", value=-10.50), dict(field="refund", op="<=", value=2)])
    assert filtered.logical_sql == ("SELECT sku, SUM(profit), SUM(refund) FROM finance GROUP BY sku "
                                    "HAVING SUM(profit) >= -10.5 AND SUM(refund) <= 2")


def test_no_dimension_total_and_scope_outside_logical_sql(catalog):
    total = _bind("美国站 A100 总销量", db=catalog, sku_codes=["A100"], sites=["US"])
    assert total.logical_sql == "SELECT SUM(quantity) FROM sales"
    assert (total.sku_code, total.store_id) == ("SKU-A100", US)
    named = _bind("按仓库汇总桌面双层金属收纳架的可用库存", db=catalog, domains=["stock"],
                  sql_metrics=["available"], product_names=["桌面双层金属收纳架"], group_by=["warehouse"],
                  warehouses=["FBA-US-ONT8"], params={"store_id": US})
    assert named.logical_sql == "SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse"
    assert (named.sku_code, named.warehouse_id, named.store_id) == ("SKU-A100", WEST, US)
    assert named.sources == {"sku_code": "ir", "warehouse_id": "ir", "store_id": "page"}
    assert _bind("英国站 A100 总销量", db=catalog, sku_codes=["A100"], sites=["UK"]).status == "clarify"
    assert _bind("A999 总销量", db=catalog, sku_codes=["A999"]).status == "clarify"
    with pytest.raises(PermissionError):
        _bind("A400 总销量", db=catalog, user=OPS, sku_codes=["A400"])
    with pytest.raises(PermissionError):
        _bind("A400 总销量", db=catalog, user=OPS)


def test_question_scope_survives_ir_omissions_and_unauthorized_scope_wins():
    with pytest.raises(PermissionError):
        _bind("英国站销量前三名", user=OPS, group_by=["sku"], sites=["UK"], params={"store_id": US}, top_n=3)
    with pytest.raises(PermissionError, match="成本和利润"):
        _bind("哪个店铺贡献利润最高", user=OPS, domains=["profit"], sql_metrics=["profit"],
              group_by=["store"], singular_extreme=True)
    assert _bind("英国站按SKU汇总销量", sites=["US"], group_by=["sku"]).status == "clarify"
    assert _bind("A100和A200按日期汇总销量", group_by=["day"]).status == "fallback"


@pytest.mark.parametrize("user,fields", [
    (OPS, dict(sites=["UK"])),
    (OPS, dict(domains=["profit"], sql_metrics=["profit"])),
    (OPS, dict(sites=["UK"], params={"store_id": US})),
    (OPS, dict(sites=["US"], params={"store_id": UK})),
    (OPS, dict(domains=["stock"], sql_metrics=["available"], warehouses=["英国仓"], params={"warehouse_id": WEST})),
    (OPS, dict(domains=["stock"], sql_metrics=["available"], sites=["US"], warehouses=["英国仓"],
               params={"store_id": US, "warehouse_id": WEST, "sales_window_days": 7})),
    (replace(USER, allowed_modules=()), {}),
    (replace(USER, allowed_store_ids=()), {}),
    (replace(USER, allowed_warehouse_ids=()), dict(domains=["stock"], sql_metrics=["available"])),
    (replace(USER, role="warehouse"), {}),
])
def test_permissions_are_not_swallowed_by_conflicts(user, fields):
    with pytest.raises(PermissionError):
        _bind("按SKU汇总", user=user, group_by=["sku"], **fields)


@pytest.mark.parametrize("fields,hint", [
    (dict(group_by=["warehouse"]), "不支持按仓库"),
    (dict(agg="avg"), "仅支持求和汇总"),
    (dict(domains=["stock"], sql_metrics=["available"], sales_window_days=7), "库存快照"),
    (dict(sales_window_days=45), "30"),
    (dict(domains=["ads"], sql_metrics=["spend"], sales_window_days=45), "30"),
    (dict(domains=["profit"], sql_metrics=["profit"], sales_window_days=45), "30"),
    (dict(params={"sales_window_days": 14}, sales_window_days=7), "一致"),
    (dict(sites=["US"], params={"store_id": UK}), "一致"),
    (dict(is_write_request=True, task_kind="chat"), "只读统计"),
    (dict(ambiguities=["private model text"]), "请明确统计指标、分组维度与查询范围。"),
    (dict(filters=[dict(field="quantity", op="!=", value=1)]), "不等于"),
    (dict(filters=[dict(field="shipped", op="=", value=1)]), "筛选指标"),
    (dict(filters=[dict(field="quantity", op=">", value=0.00001)]), "未执行查询"),
])
def test_invalid_requests_return_only_clarification(fields, hint):
    result = _bind("按SKU汇总销量", **{"group_by": ["sku"], **fields})
    assert result.status == "clarify" and hint in result.clarify_message
    assert "private model text" not in result.clarify_message


def test_original_period_conflict_is_not_silently_rewritten():
    assert _bind("近七天按SKU汇总销量", group_by=["sku"], sales_window_days=14).status == "clarify"


@pytest.mark.parametrize("fields", [
    dict(task_kind="method_policy"), dict(task_kind="hypothetical_calc"), dict(task_kind="diagnostic"),
    dict(task_kind="followup"), dict(task_kind="chat"), dict(domains=["sales", "ads"]), dict(domains=["restock"]),
    dict(has_condition=True), dict(condition_threshold_days=0), dict(needs_decision_review=True),
    dict(assumptions=["假定"]), dict(filter_logic="or"), dict(params={"query_mode": "nl2sql"}),
    dict(stock_metric="coverage_days"), dict(stock_metric="average_age"),
    dict(sku_codes=["A100", "A200"]), dict(product_names=["产品一", "产品二"]),
    dict(sql_metrics=[]), dict(sql_metrics=["profit"]),
    dict(filters=[dict(field="cover_days", op="<", value=7)]),
    dict(filters=[dict(field="risk_tag", op="=", value="slow")]),
    dict(filters=[dict(field="quantity", op=">", value="20")]),
    dict(filters=[dict(field="quantity", op=">", value=float("inf"))]),
])
def test_outside_slice_falls_back(fields):
    assert _bind("按SKU汇总销量", group_by=["sku"], **fields) == BoundSqlQuery("fallback")


@pytest.mark.parametrize("q", [
    "按SKU统计ACOS", "按SKU统计ROAS", "按SKU统计TACOS", "按SKU统计贡献利润率",
    "按SKU对比销售额", "比较各店销量", "按SKU汇总订单量", "销售额跨币种合计", "销量环比",
    "按仓库看覆盖天数", "销量下降原因", "换算为美元的销售额", "库存还能卖几天",
])
def test_advanced_intents_do_not_require_even_a_catalog_read(q):
    assert _bind(q, user=None, group_by=["sku"]) == BoundSqlQuery("fallback")


def test_simple_sku_reports_stay_on_original_readers():
    assert _bind("A100 库存", domains=["stock"], sku_codes=["A100"], sql_metrics=["available"]).status == "fallback"
    assert _bind("A100 最近7天销量", sku_codes=["A100"], sales_window_days=7).status == "fallback"
    assert _bind("A100 的库存", domains=["stock"], sku_codes=["A100"], sql_metrics=["available"],
                 agg="sum").status == "fallback"
