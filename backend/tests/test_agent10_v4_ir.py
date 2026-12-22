"""Stage 1 Slice 1 deterministic tests for ToolCapability and IntentIR.

Zero model calls, zero mocks, zero database connections, zero network calls.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.ai.copilot import intent_ir
from app.ai.registry import BUILTIN_TOOL_CAPABILITIES, ToolCapability, ToolRegistry
from app.ai.runtime.budget import ExecutionBudget, budget_scope
from app.core.config import settings


# ---------------------------------------------------------------------------
# 1. Feature flag default
# ---------------------------------------------------------------------------


def test_v4_ir_feature_flag_defaults_false():
    assert settings.copilot_v4_ir_enabled is False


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
