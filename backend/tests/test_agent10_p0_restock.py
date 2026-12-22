"""Round 6 P0 deterministic tests for replenishment parameter validation before tool calls.

Covers the shared ``validate_restock_constraints`` guard, ``Plan._bind_restock_parameters``
and pre-call checks in ``demo`` and ``risk_reports`` without model stubs or database access.
No real replenishment calculation is executed when constraints are unsupported or conflicting.
"""
from __future__ import annotations

from datetime import date
from typing import NamedTuple

import pytest

from app.ai.copilot import business_analysis, demo, risk_reports
from app.ai.copilot.analysis_scope import Report
from app.ai.copilot.restock_guard import validate_restock_constraints
from app.ai.copilot.task_plan import Plan
from app.core.security import UserContext


class _Span(NamedTuple):
    quote: str
    gate: bool


def _bind_restock(clause: str, *, gated: bool = True, quote: str = "测算补货"):
    q = f"查A100美西仓库存，如果覆盖不足7天就{clause}。" if gated else f"A100美西仓{clause}"
    plan = Plan(q, {}, {})
    source = plan.condition.yes if gated else q
    args: dict = {}
    bound = plan._bind_restock_parameters(_Span(quote, gated), args, quote, "SKU-A100", source)
    return bound, args


@pytest.mark.parametrize("clause", [
    "按14天销量，测算补货",
    "按近14天销量，测算补货",
])
def test_p0_plan_blocks_unsupported_sales_window_even_with_short_quote(clause):
    """N01, T01, T02, E10, T03, A15: short model quote must not bypass 14-day sales basis."""
    with pytest.raises(ValueError, match="7 天销量"):
        _bind_restock(clause, gated=True, quote="测算补货")


@pytest.mark.parametrize("clause,match", [
    ("测算补货，补到能卖14天并查近7天销量", "14 天"),
    ("测算补货，目标是两周", "14 天"),
    ("测算补货，目标是30天，改成目标是14天", "冲突"),
    ("测算补货，补到能卖半个月", "目标覆盖天数"),
    ("测算补货，目标覆盖15天并查我的待办", "15 天"),
])
def test_p0_plan_blocks_unsupported_or_conflicting_target_days(clause, match):
    """E09, E11, A16, A18-A20: unsupported, conflicting, or unparseable targets stop before tool call."""
    with pytest.raises(ValueError, match=match):
        _bind_restock(clause, gated=True, quote="测算补货")


def test_p0_plan_blocks_non_gated_unsupported_target():
    """A17: non-conditional restock with 14-day target must also stop before tool call."""
    with pytest.raises(ValueError, match="14 天"):
        _bind_restock("测算补货，补到能卖14天", gated=False, quote="测算补货")


def test_p0_plan_allows_independent_sales_task_with_default_restock():
    """R01, A13: sibling 14-day sales query must not contaminate independent default restock."""
    bound, args = _bind_restock("查近14天销量并测算补货", gated=True, quote="测算补货")
    assert bound == "SKU-A100 补货测算"
    assert "sales_window_days" not in args
    assert "target_cover_days" not in args


def test_p0_plan_allows_explicit_30d_target_and_7d_sales():
    """E08, A14: supported 7-day sales window and 30-day target coverage remain executable."""
    bound_target, args_target = _bind_restock("测算补货，目标是30天", gated=True, quote="测算补货")
    assert bound_target == "SKU-A100 目标覆盖30天 补货测算"
    assert args_target.get("target_cover_days") == 30
    assert "sales_window_days" not in args_target

    bound_both, args_both = _bind_restock("按近7天销量，测算补货，目标是30天", gated=True, quote="测算补货")
    assert bound_both == "SKU-A100 目标覆盖30天 补货测算"
    assert args_both.get("target_cover_days") == 30
    assert "sales_window_days" not in args_both


def test_p0_guard_rejects_mismatched_quote_vs_clause():
    """A shortened or rewritten model quote claiming 7d/30d must not override the user's clause."""
    with pytest.raises(ValueError, match="冲突|7 天销量"):
        validate_restock_constraints(quote="按近7天销量测算补货", clause="按近14天销量，测算补货")
    with pytest.raises(ValueError, match="冲突"):
        validate_restock_constraints(quote="目标覆盖30天测算补货", clause="测算补货，目标是14天")


@pytest.mark.parametrize("q,match", [
    ("A100美西仓按14天销量，测算补货", "7 天销量"),
    ("A100美西仓按近14天销量，测算补货", "7 天销量"),
    ("A100美西仓测算补货，补到能卖14天", "14 天"),
    ("A100美西仓测算补货，目标是30天，改成目标是14天", "冲突"),
    ("A100美西仓测算补货，目标是45天", "仅支持目标覆盖 30 天.*45 天"),
    ("A100美西仓测算补货，14天呢？", "近 7 天销量.*目标覆盖 30 天.*请明确"),
    ("A100美西仓测算补货，补到能卖半个月", "目标覆盖天数"),
])
def test_p0_demo_resolve_blocks_unsupported_direct_restock(q, match):
    """Direct chat path must apply the exact same pre-call restock constraints as Plan."""
    with pytest.raises(ValueError, match=match):
        demo.resolve(None, None, {"question": q}, "SKU-A100", {}, [])


def test_p0_demo_resolve_allows_supported_direct_restock():
    """Direct chat path must keep valid 7-day sales / 30-day target and default restock."""
    _, code_default, scope_default, _ = demo.resolve(
        None, None, {"question": "A100美西仓测算补货"}, "SKU-A100", {}, []
    )
    assert code_default == "SKU-A100" and scope_default["domain"] == "restock"
    assert scope_default["days"] == 7

    _, code_valid, scope_valid, _ = demo.resolve(
        None, None, {"question": "A100美西仓按近7天销量，测算补货，目标是30天"}, "SKU-A100", {}, []
    )
    assert code_valid == "SKU-A100" and scope_valid["domain"] == "restock"
    assert scope_valid["days"] == 7

    _, _, target_only, _ = demo.resolve(
        None, None, {"question": "A100美西仓测算补货，目标是30天"}, "SKU-A100", {}, []
    )
    assert target_only["days"] == 7


@pytest.mark.parametrize("q", ["那14天呢？", "改成14天呢？", "那30天呢？", "7天"])
def test_p0_restock_followup_requires_explicit_period_role(q):
    last = {"sku_code": "SKU-A100", "demo_scope": {"domain": "restock", "days": 7}}
    with pytest.raises(ValueError, match="近 7 天销量.*目标覆盖 30 天.*请明确"):
        demo.resolve(None, None, {"question": q}, None, last, [])


def test_p0_restock_followup_allows_sku_change_without_period():
    last = {"sku_code": "SKU-A100", "demo_scope": {"domain": "restock", "days": 7}}
    _, code, scope, _ = demo.resolve(None, None, {"question": "换SKU-A200呢？"}, "SKU-A200", last, [])
    assert code == "SKU-A200"
    assert scope["domain"] == "restock" and scope["days"] == 7


@pytest.mark.parametrize("q,match", [
    ("A100近7天和近30天销量", "一致的统计周期"),
    ("A100近45天广告", "1 至 30 天"),
    ("近10天经营晨报", "晨报支持近 7、14 或 30 天"),
])
def test_p0_other_demo_domains_keep_period_limits(q, match):
    with pytest.raises(ValueError, match=match):
        demo.resolve(None, None, {"question": q}, "SKU-A100", {}, [])


@pytest.mark.parametrize("q", ["A100美西仓按近14天销量，测算补货", "那30天呢？"])
def test_p0_demo_report_never_invokes_tool_when_constraints_fail(q):
    """Defense-in-depth: demo.report returns clarify with zero tool calls if bypassed."""
    calls: list[str] = []

    class _Registry:
        def invoke(self, name, **kwargs):
            calls.append(name)
            raise AssertionError("get_replenishment_calculation must not be called")

    class _User:
        def require_scenario(self, name):
            return None

    state = {
        "question": q,
        "sku_code": "SKU-A100",
        "store_id": "store-amz-us",
        "warehouse_id": "wh-fba-us",
        "demo_scope": {"domain": "restock"},
        "graph_trace": [],
    }
    result = demo.report(None, _User(), state, _Registry())
    assert calls == []
    assert result["answer_status"] == "clarify"
    assert "evidence" not in result
    assert "record_list" not in result


@pytest.mark.parametrize("q,match", [
    ("A100美西仓建议补多少，按14天日均销量算？", "7 天销量"),
    ("A100美西仓建议补多少，备货14天？", "目标覆盖 30 天.*14 天"),
])
def test_p0_risk_replenishment_rejects_before_query(q, match):
    assert business_analysis.select_report(q) == "补货试算"
    calls: list[str] = []

    class _Report(Report):
        def query(self, source, **kwargs):
            calls.append(source)
            raise AssertionError("Replenishment must stop before querying any tool")

    user = UserContext(
        user_id="u-buyer", username="buyer", display_name="采购", role="buyer",
        allowed_modules=("procurement",), allowed_store_ids=("store-amz-us",),
        allowed_warehouse_ids=("wh-fba-us",),
    )
    report = _Report(None, user, q, "SKU-A100", "store-amz-us", "wh-fba-us", day=date(2026, 12, 11))
    with pytest.raises(ValueError, match=match):
        risk_reports.replenishment(report)
    assert calls == []
    assert report.evidence == []
