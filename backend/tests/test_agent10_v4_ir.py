"""Stage 1 Slice 1 deterministic tests for ToolCapability and IntentIR.

Zero model calls, zero mocks, zero database connections, zero network calls.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError
from sqlalchemy import column, table

from app.ai.copilot import intent_ir
from app.ai.copilot.sql_compiler import compile_query
from app.ai.copilot.sql_views import FINANCE, INVENTORY, SALES
from app.ai.registry import BUILTIN_TOOL_CAPABILITIES, ToolCapability, ToolRegistry
from app.ai.runtime.budget import ExecutionBudget, budget_scope
from app.ai.runtime.goals import sql_spec_from_ir, validate_sql_against_goal
from app.core.config import settings


def _compile(view, sql: str) -> str:
    cols = [column(key) for key in (*view.dimensions, *view.measures)]
    _, _, canonical = compile_query(sql, view, table(view.name, *cols))
    return canonical


# ---------------------------------------------------------------------------
# 1. Feature flag default
# ---------------------------------------------------------------------------


def test_v4_ir_feature_flag_defaults_true():
    assert settings.copilot_v4_ir_enabled is True


# ---------------------------------------------------------------------------
# 2. ToolCapability & ToolRegistry.validate_parameters
# ---------------------------------------------------------------------------


def test_v4_builtin_capabilities_available_without_importing_domain_tools():
    reg = ToolRegistry()
    for tool_name in (
        "get_replenishment_calculation",
        "get_sku_inventory",
        "get_sku_sales_metrics",
        "get_ad_metrics",
    ):
        cap = reg.get_capability(tool_name)
        assert isinstance(cap, ToolCapability)
        assert cap == BUILTIN_TOOL_CAPABILITIES[tool_name]
        assert cap.read_only is True
        assert cap.creates_draft is False


def test_v4_replenishment_capability_validation():
    reg = ToolRegistry()
    assert reg.validate_parameters("get_replenishment_calculation") is None
    assert reg.validate_parameters("get_replenishment_calculation", sales_window_days=7) is None
    assert (
        reg.validate_parameters(
            "get_replenishment_calculation",
            sales_window_days=7,
            target_cover_days=30,
        )
        == 30
    )

    with pytest.raises(ValueError, match="7 天销量"):
        reg.validate_parameters("get_replenishment_calculation", sales_window_days=14)
    with pytest.raises(ValueError, match="仅支持目标覆盖 30 天"):
        reg.validate_parameters("get_replenishment_calculation", target_cover_days=14)
    with pytest.raises(ValueError, match="45"):
        reg.validate_parameters("get_replenishment_calculation", target_cover_days=45)
    with pytest.raises(ValueError, match="冲突.*目标覆盖天数"):
        reg.validate_parameters(
            "get_replenishment_calculation",
            target_cover_days=30,
            extra_targets=(14,),
        )
    with pytest.raises(ValueError, match="冲突.*销量窗口"):
        reg.validate_parameters(
            "get_replenishment_calculation",
            sales_window_days=7,
            extra_windows=(14,),
        )
    with pytest.raises(ValueError, match="目标覆盖天数"):
        reg.validate_parameters("get_replenishment_calculation", unparseable_target=True)


def test_v4_inventory_sales_and_ads_capability_validation():
    reg = ToolRegistry()
    for win in (7, 14, 30):
        assert (
            reg.validate_parameters(
                "get_sku_inventory",
                sales_window_days=win,
                metric="coverage_days",
                agg="avg",
            )
            is None
        )
    with pytest.raises(ValueError, match="21"):
        reg.validate_parameters("get_sku_inventory", sales_window_days=21)
    with pytest.raises(ValueError, match="指标"):
        reg.validate_parameters("get_sku_inventory", metric="profit")
    with pytest.raises(ValueError, match="聚合方式"):
        reg.validate_parameters("get_sku_inventory", agg="median")

    for tool_name in ("get_sku_sales_metrics", "get_ad_metrics"):
        assert reg.validate_parameters(tool_name, sales_window_days=1) is None
        assert reg.validate_parameters(tool_name, sales_window_days=30) is None
        with pytest.raises(ValueError, match="1 至 30"):
            reg.validate_parameters(tool_name, sales_window_days=0)
        with pytest.raises(ValueError, match="1 至 30"):
            reg.validate_parameters(tool_name, sales_window_days=31)


def test_v4_registry_register_and_list_metadata_exposes_sanitized_capability():
    reg = ToolRegistry()

    @reg.register(
        name="get_sku_inventory",
        owner="inventory",
        domain="inventory",
        description="库存查询",
        capability=BUILTIN_TOOL_CAPABILITIES["get_sku_inventory"],
    )
    def _dummy(db, user, **_kw):
        return {}

    meta = reg.list_metadata()
    assert len(meta) == 1
    cap_meta = meta[0]["capability"]
    assert cap_meta["supported_sales_windows"] == [7, 14, 30]
    assert cap_meta["read_only"] is True
    assert "unsupported_window_hint" not in cap_meta


# ---------------------------------------------------------------------------
# 3. IntentIR JSON validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "task_kind",
    ["fact_query", "method_policy", "hypothetical_calc", "diagnostic", "followup", "chat"],
)
def test_v4_intent_ir_accepts_all_task_kinds(task_kind: str):
    raw = json.dumps({"task_kind": task_kind, "confidence": 0.9}, ensure_ascii=False)
    ir = intent_ir.validate_intent_ir_json(raw)
    assert ir.task_kind == task_kind
    assert ir.confidence == 0.9


def test_v4_intent_ir_separates_windows_normalizes_skus_and_strips_fences():
    payload = {
        "task_kind": "fact_query",
        "domains": ["stock", "restock", "stock"],
        "sku_codes": ["a100", "SKU-A100", " SKU-A300 "],
        "sites": ["US", "US"],
        "warehouses": ["美西仓", " 美西仓 "],
        "sales_window_days": 14,
        "condition_threshold_days": 7,
        "target_cover_days": 30,
        "stock_metric": "coverage_days",
        "top_n": 3,
        "sort_dir": "desc",
        "agg": "sum",
        "group_by": ["sku", "sku"],
        "filters": [{"field": "damaged", "op": ">=", "value": 2, "unit": "件"}],
        "filter_logic": "and",
        "has_condition": True,
        "is_write_request": False,
        "needs_decision_review": True,
        "confidence": 0.85,
    }
    raw = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    ir = intent_ir.validate_intent_ir_json(raw)
    assert ir.domains == ["stock", "restock"]
    assert ir.sku_codes == ["SKU-A100", "SKU-A300"]
    assert ir.sites == ["US"]
    assert ir.warehouses == ["美西仓"]
    assert ir.group_by == ["sku"]
    assert ir.sales_window_days == 14
    assert ir.condition_threshold_days == 7
    assert ir.target_cover_days == 30
    assert ir.filters[0].field == "damaged" and ir.filters[0].value == 2


@pytest.mark.parametrize(
    "bad_raw",
    [
        "",
        "not json",
        json.dumps({"task_kind": "fact_query", "user_id": "u-admin"}),
        json.dumps({"task_kind": "fact_query", "sql": "SELECT * FROM sales"}),
        json.dumps({"task_kind": "unknown_kind"}),
        json.dumps({"task_kind": "fact_query", "sku_codes": ["DROP TABLE"]}),
        json.dumps({"task_kind": "fact_query", "top_n": 51}),
    ],
)
def test_v4_intent_ir_rejects_extra_or_invalid_fields(bad_raw: str):
    with pytest.raises((ValidationError, ValueError)):
        intent_ir.validate_intent_ir_json(bad_raw)


# ---------------------------------------------------------------------------
# 4. parse_intent_ir budget exhaustion guard (0 model calls)
# ---------------------------------------------------------------------------


def test_v4_parse_intent_ir_stops_on_exhausted_budget_without_calling_model():
    exhausted = ExecutionBudget(seconds=0.0, max_reads=1)
    with budget_scope(exhausted):
        ir, model, err = intent_ir.parse_intent_ir("查美国站 A100 近14天库存")
    assert ir is None
    assert model is None
    assert err == "budget_exhausted"
    assert exhausted.model_calls_used() == 0


def test_v4_optional_data_context_keeps_legacy_payload_and_parser_guards():
    question = "追查利润去了哪里"
    legacy = {"question": question, "turns_summary": [], "page_filters": {}}
    assert intent_ir._build_ir_payload(question) == legacy
    assert intent_ir._build_ir_payload(question, data_context=None) == legacy
    assert intent_ir._build_ir_payload(question, data_context={}) == legacy
    exhausted = ExecutionBudget(seconds=0)
    with budget_scope(exhausted):
        for context in (None, {"business_day": "2026-12-11"}):
            assert intent_ir.parse_intent_ir(question, data_context=context) == (None, None, "budget_exhausted")
    assert exhausted.model_calls_used() == 0


def test_v4_ir_payload_only_includes_public_typed_catalog_fields():
    context = {
        "business_day": "2026-12-11",
        "role": "admin", "user_id": "u-private", "allowed_store_ids": ["*"],
        "stores": [
            {"site": "US", "store_id": "private", "store_code": "AMZ-US", "store_name": "美站",
             "currency": "USD", "revenue": 2123},
            {"site": "DE", "store_code": "unexpected"},
        ],
        "warehouses": [
            {"code": "ONT8", "name": "美西仓", "type": "fba_us", "warehouse_id": "private", "on_hand": 93},
            {"name": {"role": "admin"}}, None,
        ],
        "skus": [
            {"sku_code": "SKU-A100", "title": "收纳架", "sku_id": "private", "unit_cost": 25,
             "sale_price": 55, "profit": 123, "available": 11, "sites": ["US", "US", "DE", {"cost": 7}]},
            {"sku_code": {"user_id": "private"}, "title": 100, "sites": "UK"},
        ],
        "catalog_truncated": True,
    }
    payload = intent_ir._build_ir_payload("收纳架还能卖几天？", data_context=context)
    assert payload["data_context"] == {
        "business_day": "2026-12-11",
        "stores": [{"site": "US", "store_code": "AMZ-US", "store_name": "美站", "currency": "USD"}],
        "warehouses": [{"code": "ONT8", "name": "美西仓", "type": "fba_us"}],
        "skus": [{"sku_code": "SKU-A100", "title": "收纳架", "sites": ["US"]}],
        "catalog_truncated": True,
    }
    assert intent_ir._sanitize_data_context({"business_day": "no", "catalog_truncated": 1, "skus": {}}) == {}


# ---------------------------------------------------------------------------
# 5. Stage 1 Slice 2: display names, SQL IntentIR fields, & IR SQL validator
# ---------------------------------------------------------------------------


def test_v4_s2_registry_errors_use_display_names_without_internal_tool_ids():
    reg = ToolRegistry()
    with pytest.raises(ValueError) as exc_win:
        reg.validate_parameters("get_sku_inventory", sales_window_days=21)
    assert "get_sku_inventory" not in str(exc_win.value)
    assert "库存查询" in str(exc_win.value) and "21" in str(exc_win.value)

    with pytest.raises(ValueError) as exc_metric:
        reg.validate_parameters("get_sku_inventory", metric="profit")
    assert "get_sku_inventory" not in str(exc_metric.value) and "库存查询" in str(exc_metric.value)

    with pytest.raises(ValueError) as exc_agg:
        reg.validate_parameters("get_sku_inventory", agg="median")
    assert "get_sku_inventory" not in str(exc_agg.value) and "库存查询" in str(exc_agg.value)

    with pytest.raises(ValueError) as exc_sales:
        reg.validate_parameters("get_sku_sales_metrics", sales_window_days=45)
    assert "get_sku_sales_metrics" not in str(exc_sales.value) and "销量查询" in str(exc_sales.value)

    with pytest.raises(ValueError) as exc_ads:
        reg.validate_parameters("get_ad_metrics", sales_window_days=0)
    assert "get_ad_metrics" not in str(exc_ads.value) and "广告查询" in str(exc_ads.value)

    # Replenishment preserves all V3 required error keywords without leaking internal name.
    for kwargs, keyword in (
        ({"sales_window_days": 14}, "7 天销量"),
        ({"target_cover_days": 14}, "仅支持目标覆盖 30 天"),
        ({"target_cover_days": 30, "extra_targets": (14,)}, "冲突"),
        ({"unparseable_target": True}, "目标覆盖天数"),
    ):
        with pytest.raises(ValueError) as exc_r:
            reg.validate_parameters("get_replenishment_calculation", **kwargs)
        msg = str(exc_r.value)
        assert keyword in msg and "get_replenishment_calculation" not in msg


def test_v4_s2_intent_ir_sql_metrics_singular_extreme_and_extended_filters():
    payload = {
        "task_kind": "fact_query",
        "domains": ["ads"],
        "sql_metrics": ["spend", "attributed_sales", "spend"],
        "group_by": ["sku"],
        "top_n": 3,
        "sort_dir": "desc",
        "singular_extreme": False,
        "filters": [
            {"field": "spend", "op": ">", "value": 100, "unit": "USD"},
            {"field": "on_hand", "op": ">=", "value": 1},
            {"field": "profit", "op": "<", "value": 0},
        ],
    }
    ir = intent_ir.validate_intent_ir_json(json.dumps(payload, ensure_ascii=False))
    assert ir.sql_metrics == ["spend", "attributed_sales"]
    assert ir.singular_extreme is False
    assert [f.field for f in ir.filters] == ["spend", "on_hand", "profit"]

    with pytest.raises((ValidationError, ValueError)):
        intent_ir.validate_intent_ir_json(
            json.dumps({"task_kind": "fact_query", "sql_metrics": ["bogus_metric"]})
        )
    with pytest.raises((ValidationError, ValueError)):
        intent_ir.validate_intent_ir_json(
            json.dumps({"task_kind": "fact_query", "filters": [{"field": "unknown", "op": "<", "value": 1}]})
        )


def test_v4_s2_sql_spec_from_ir_and_validate_top_n_matrix():
    ir = intent_ir.IntentIR(
        task_kind="fact_query",
        domains=["sales"],
        sql_metrics=["quantity"],
        group_by=["sku"],
        top_n=3,
        sort_dir="desc",
        singular_extreme=False,
    )
    spec = sql_spec_from_ir(ir)
    assert spec == {
        "view": "sales",
        "metrics": frozenset({"quantity"}),
        "metric_aggs": frozenset({("sum", "quantity")}),
        "dimensions": frozenset({"sku"}),
        "sort": "desc",
        "limit": 3,
        "order_expr": "sum_quantity",
        "having": frozenset(),
        "allow_limit_one": False,
    }

    base = "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency"
    ok, reasons = validate_sql_against_goal("", _compile(SALES, f"{base} ORDER BY SUM(quantity) DESC LIMIT 3"), ir=ir)
    assert ok, reasons

    # Reject wrong limit, missing limit, wrong sort direction, extra day (A04), missing sku (A11).
    for bad_sql, hint in (
        (f"{base} ORDER BY SUM(quantity) DESC LIMIT 10", "前 3 名"),
        (f"{base} ORDER BY SUM(quantity) DESC", "未限制"),
        (f"{base} ORDER BY SUM(quantity) ASC LIMIT 3", "降序"),
        (
            "SELECT sku, day, currency, SUM(quantity) FROM sales GROUP BY sku, day, currency "
            "ORDER BY SUM(quantity) DESC LIMIT 3",
            "未要求的分组维度",
        ),
        ("SELECT currency, SUM(quantity) FROM sales GROUP BY currency ORDER BY SUM(quantity) DESC LIMIT 3", "缺少分组维度"),
    ):
        bad_ok, bad_reasons = validate_sql_against_goal("", _compile(SALES, bad_sql), ir=ir)
        assert not bad_ok and any(hint in r for r in bad_reasons), (bad_sql, bad_reasons)


def test_v4_s2_ir_inventory_agg_and_having_validation():
    ir_avg = intent_ir.IntentIR(
        task_kind="fact_query",
        domains=["stock"],
        sql_metrics=["available"],
        group_by=["warehouse"],
        agg="avg",
    )
    ok_avg, reasons_avg = validate_sql_against_goal(
        "",
        _compile(INVENTORY, "SELECT warehouse, AVG(available) FROM inventory GROUP BY warehouse"),
        ir=ir_avg,
    )
    assert ok_avg, reasons_avg
    ok_sum_wrong, reasons_sum = validate_sql_against_goal(
        "",
        _compile(INVENTORY, "SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse"),
        ir=ir_avg,
    )
    assert not ok_sum_wrong and any("聚合方式不匹配" in r for r in reasons_sum)

    ir_having = intent_ir.IntentIR(
        task_kind="fact_query",
        domains=["stock"],
        sql_metrics=["available"],
        group_by=["sku"],
        filters=[
            intent_ir.FilterSpec(field="available", op="<", value=20, unit="件"),
            # Non-SQL inventory filters must be ignored by HAVING extraction.
            intent_ir.FilterSpec(field="cover_days", op="<", value=7),
            intent_ir.FilterSpec(field="risk_tag", op="=", value="stockout_critical"),
        ],
    )
    assert sql_spec_from_ir(ir_having)["having"] == frozenset({("sum_available", "<", "20")})
    base = "SELECT sku, SUM(available) FROM inventory GROUP BY sku"
    ok_h, reasons_h = validate_sql_against_goal("", _compile(INVENTORY, f"{base} HAVING SUM(available) < 20"), ir=ir_having)
    assert ok_h, reasons_h
    for bad_sql, hint in (
        (base, "筛选阈值不匹配"),
        (f"{base} HAVING SUM(available) < 10", "筛选阈值不匹配"),
        (f"{base} HAVING SUM(available) < 20 AND SUM(available) > 0", "未要求的筛选条件"),
    ):
        bad_ok, bad_reasons = validate_sql_against_goal("", _compile(INVENTORY, bad_sql), ir=ir_having)
        assert not bad_ok and any(hint in r for r in bad_reasons), (bad_sql, bad_reasons)


def test_v4_s2_ir_singular_extreme_vs_full_summary_a05():
    ir_extreme = intent_ir.IntentIR(
        task_kind="fact_query",
        domains=["profit"],
        sql_metrics=["profit"],
        group_by=["store"],
        sort_dir="desc",
        top_n=None,
        singular_extreme=True,
    )
    base_fin = "SELECT store, currency, SUM(profit) FROM finance GROUP BY store, currency"
    assert validate_sql_against_goal("", _compile(FINANCE, f"{base_fin} ORDER BY SUM(profit) DESC"), ir=ir_extreme)[0]
    assert validate_sql_against_goal("", _compile(FINANCE, f"{base_fin} ORDER BY SUM(profit) DESC LIMIT 1"), ir=ir_extreme)[0]
    bad_3, r_3 = validate_sql_against_goal("", _compile(FINANCE, f"{base_fin} ORDER BY SUM(profit) DESC LIMIT 3"), ir=ir_extreme)
    assert not bad_3 and any("未要求条数限制" in r for r in r_3)
    bad_dir, r_dir = validate_sql_against_goal("", _compile(FINANCE, f"{base_fin} ORDER BY SUM(profit) ASC LIMIT 1"), ir=ir_extreme)
    assert not bad_dir and any("排序方向" in r for r in r_dir)

    # Full summary (A05): singular_extreme=False & top_n=None strictly blocks LIMIT 1 and LIMIT 5.
    ir_full = intent_ir.IntentIR(
        task_kind="fact_query",
        domains=["sales"],
        sql_metrics=["quantity"],
        group_by=["sku"],
        top_n=None,
        singular_extreme=False,
    )
    base_sales = "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency"
    assert validate_sql_against_goal("", _compile(SALES, base_sales), ir=ir_full)[0]
    for bad_limit in (1, 5):
        ok_bad, reasons_bad = validate_sql_against_goal(
            "",
            _compile(SALES, f"{base_sales} ORDER BY SUM(quantity) DESC LIMIT {bad_limit}"),
            ir=ir_full,
        )
        assert not ok_bad and any("未要求条数限制" in r for r in reasons_bad), (bad_limit, reasons_bad)
