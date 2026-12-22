"""Round 7 P1 deterministic tests for execution diagnostics, SQL completion,
site_summary budget enforcement, and multi-SKU timeout/missing attribution.

Zero model calls, zero network calls, zero external database dependencies.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import column, table

from app.ai.copilot import answer_modes, orchestrator, site_summary
from app.ai.copilot.sql_compiler import compile_query
from app.ai.copilot.sql_views import ADS, INVENTORY, SALES
from app.ai.registry import tool_registry
from app.ai.runtime.budget import ExecutionBudget, budget_scope
from app.ai.runtime.goals import (
    evaluate_plan_goals,
    extract_clause_goals,
    extract_sql_spec,
    task_matches_goal,
    validate_sql_against_goal,
)
from app.ai.schemas import AIScenarioResponse, GraphStepTrace, SqlResult


def _compile(view, sql: str) -> str:
    cols = [column(key) for key in (*view.dimensions, *view.measures)]
    _, _, canonical = compile_query(sql, view, table(view.name, *cols))
    return canonical


def _resp(
    *,
    route: str = "erp_cross_domain",
    answer_status: str = "answered",
    summary: str = "【演示数据】核对结果",
    sql_result: SqlResult | None = None,
    evidence: list[dict] | None = None,
    missing_items: list[str] | None = None,
    limitations: list[str] | None = None,
    graph_trace: list[GraphStepTrace] | None = None,
) -> AIScenarioResponse:
    return AIScenarioResponse(
        scenario="global_copilot",
        agent_id="Agent 10",
        owner="core",
        route=route,
        answer_status=answer_status,
        summary=summary,
        data_as_of="2026-12-22",
        model_used="local-test",
        confidence=0.9,
        sql_result=sql_result,
        evidence=evidence or [],
        missing_items=missing_items or [],
        limitations=limitations or [],
        graph_trace=graph_trace or [],
    )


def _fake_plan(question: str, tasks: dict, progress: dict, outputs: dict) -> SimpleNamespace:
    return SimpleNamespace(
        question=question,
        condition=None,
        tasks=tasks,
        branches={},
        progress=progress,
        outputs=outputs,
        codes={},
        bound_args={},
    )


def _fake_user() -> SimpleNamespace:
    return SimpleNamespace(
        user_id="u-admin",
        explicit_identity=True,
        can_view_cost=True,
        can_view_money=True,
        require_module_access=lambda _m: None,
        can_access_store=lambda _sid: True,
        require_store_access=lambda _sid: None,
    )


# ---------------------------------------------------------------------------
# 1. answer_modes sensitive check (E31 / T11 / N15-N16)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "SKU-A100@FBA-US-ONT8 可用库存 · 12 件 2026-12-22",
        "SKU-A100@store-amz-us 近七天销量 · 45 件 2026-12-22",
        "SKU-A300@SZ-CN 在途数量 · 0 件 2026-12-22",
        "核对 SKU-A100@FBA-US-ONT8。",
    ],
)
def test_r7_p1_answer_modes_allows_internal_sku_refs(text: str):
    assert answer_modes.contains_sensitive_fact(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "联系 ops@example.com 核对",
        "user.name+tag@sub.domain.co.uk",
        "SKU-A100@evil.com",
        "SKU-A100@FBA-US-ONT8 ops@example.com",
        "SKU-A100@FBA-US-ONT8 13800138000",
        "联系电话 13800138000",
        "手机号已脱敏",
        "银行卡信息",
        "身份证信息",
        "密钥泄露风险",
        "https://example.com/report",
        "http://internal.local/x",
    ],
)
def test_r7_p1_answer_modes_blocks_real_sensitive_content(text: str):
    assert answer_modes.contains_sensitive_fact(text) is True


def test_r7_p1_answer_modes_review_blocks_email_fact_without_model():
    result = _resp(
        evidence=[
            {
                "source_type": "domain_tool",
                "source_id": "get_sku_inventory",
                "metric": "联系人",
                "value": "ops@example.com",
                "time_range": "2026-12-22",
            }
        ]
    )
    reviewed = answer_modes.review(None, _fake_user(), "库存怎么优化？", result)
    assert "不适合发送给模型" in reviewed.summary
    assert reviewed.graph_trace[-1].node == "decision_review"
    assert reviewed.graph_trace[-1].status == "fallback"


# ---------------------------------------------------------------------------
# 2. Dual SQL ranking completion & E06 threshold labels / valid empty set
# ---------------------------------------------------------------------------


def test_r7_p1_dual_ranking_accepts_verified_nl2sql_even_when_tool_tagged_ads():
    first = "美国站近7天按 SKU 汇总销量，取前3名"
    second = "美国站近7天按 SKU 汇总广告花费，取前3名"
    question = f"{first}；{second}"
    goals = extract_clause_goals(question, branch="main")
    assert len(goals) == 2 and [g.sql_view for g in goals] == ["sales", "ads"]

    sales_sql = _compile(
        SALES,
        "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3",
    )
    ads_sql = _compile(
        ADS,
        "SELECT sku, store, currency, attribution_window, SUM(spend) FROM ads "
        "GROUP BY sku, store, currency, attribution_window ORDER BY SUM(spend) DESC LIMIT 3",
    )
    sales_out = _resp(
        route="nl2sql",
        sql_result=SqlResult(
            sql=sales_sql,
            columns=["SKU", "币种", "销量"],
            rows=[["SKU-A300", "USD", "42"], ["SKU-A100", "USD", "20"], ["SKU-A200", "USD", "10"]],
        ),
    )
    ads_out = _resp(
        route="nl2sql",
        sql_result=SqlResult(
            sql=ads_sql,
            columns=["SKU", "店铺", "币种", "归因窗口", "广告花费"],
            rows=[["SKU-A100", "US", "USD", "7d", "392.00"], ["SKU-A200", "US", "USD", "7d", "120.00"], ["SKU-A300", "US", "USD", "7d", "80.00"]],
        ),
    )
    t1 = SimpleNamespace(id=1, tool="sql", quote=first, source=None)
    t2 = SimpleNamespace(id=2, tool="ads", quote=second, source=None)
    plan = _fake_plan(
        question,
        {1: t1, 2: t2},
        {1: SimpleNamespace(status="answered", note=""), 2: SimpleNamespace(status="answered", note="")},
        {1: sales_out, 2: ads_out},
    )
    evals = evaluate_plan_goals(plan, require_completed=True)
    assert [e.status for e in evals] == ["completed", "completed"]

    # Negative controls: unexecuted ads task, wrong route, or wrong SQL view must NOT pass.
    assert not task_matches_goal(t2, goals[1], task_branch="main", output=None)
    wrong_route_out = _resp(route="erp_cross_domain", sql_result=ads_out.sql_result)
    assert not task_matches_goal(t2, goals[1], task_branch="main", output=wrong_route_out)
    wrong_view_out = _resp(route="nl2sql", sql_result=sales_out.sql_result)
    assert not task_matches_goal(t2, goals[1], task_branch="main", output=wrong_view_out)


def test_r7_p1_e06_distinct_having_labels_and_valid_empty_sql_completion():
    first = "按SKU汇总可用库存，筛选可用库存低于10件的商品"
    second = "按SKU汇总可用库存，筛选可用库存低于20件的商品"
    question = f"{first}；{second}"
    goals = extract_clause_goals(question, branch="main")
    assert [g.label for g in goals] == [
        "按SKU汇总可用库存（<10）",
        "按SKU汇总可用库存（<20）",
    ]
    assert len({g.label for g in goals}) == 2

    sql_10 = _compile(INVENTORY, "SELECT sku, SUM(available) FROM inventory GROUP BY sku HAVING SUM(available) < 10")
    sql_20 = _compile(INVENTORY, "SELECT sku, SUM(available) FROM inventory GROUP BY sku HAVING SUM(available) < 20")
    empty_out_10 = _resp(
        route="nl2sql",
        answer_status="partial",
        summary="当前筛选条件下没有匹配的统计结果。",
        sql_result=SqlResult(sql=sql_10, columns=["SKU", "可用库存"], rows=[]),
        limitations=["演示库存快照"],
        graph_trace=[
            GraphStepTrace(node="authorize_view", status="ok", summary="ok"),
            GraphStepTrace(node="validate_sql", status="ok", summary="ok"),
            GraphStepTrace(node="query", status="ok", summary="empty"),
        ],
    )
    ok_out_20 = _resp(
        route="nl2sql",
        answer_status="answered",
        sql_result=SqlResult(sql=sql_20, columns=["SKU", "可用库存"], rows=[["SKU-A400", "12.00"]]),
    )
    t1 = SimpleNamespace(id=1, tool="sql", quote=first, source=None)
    t2 = SimpleNamespace(id=2, tool="sql", quote=second, source=None)
    plan = _fake_plan(
        question,
        {1: t1, 2: t2},
        {1: SimpleNamespace(status="partial", note=""), 2: SimpleNamespace(status="answered", note="")},
        {1: empty_out_10, 2: ok_out_20},
    )
    evals = evaluate_plan_goals(plan, require_completed=True)
    assert [e.status for e in evals] == ["completed", "completed"]
    assert "无匹配结果" in evals[0].note

    # Truncated / budget-guarded empty output must remain partial_evidence.
    budget_empty = _resp(
        route="nl2sql",
        answer_status="partial",
        sql_result=SqlResult(sql=sql_10, columns=["SKU", "可用库存"], rows=[]),
        limitations=["已达到本轮时间预算"],
        graph_trace=[GraphStepTrace(node="budget_guard", status="fallback", summary="time_budget")],
    )
    plan_budget = _fake_plan(
        question,
        {1: t1, 2: t2},
        {1: SimpleNamespace(status="partial", note=""), 2: SimpleNamespace(status="answered", note="")},
        {1: budget_empty, 2: ok_out_20},
    )
    assert [e.status for e in evaluate_plan_goals(plan_budget, require_completed=True)] == [
        "partial_evidence",
        "completed",
    ]

    # Missing unexecuted goal retains its threshold-specific label.
    plan_missing = _fake_plan(question, {2: t2}, {2: SimpleNamespace(status="answered", note="")}, {2: ok_out_20})
    evals_missing = evaluate_plan_goals(plan_missing, require_completed=True)
    assert evals_missing[0].status == "missing"
    assert "（<10）" in evals_missing[0].note


# ---------------------------------------------------------------------------
# 3. site_summary budget enforcement (N14)
# ---------------------------------------------------------------------------


def _fake_db_with_stores() -> SimpleNamespace:
    us = SimpleNamespace(id="store-amz-us", store_code="AMZ-US", marketplace="US", currency="USD")
    return SimpleNamespace(scalars=lambda _stmt: [us])


def test_r7_p1_site_summary_respects_exhausted_and_single_remaining_read_budget(monkeypatch):
    calls: list[str] = []
    scope_checks = 0

    def fake_invoke(name: str, **_kwargs):
        calls.append(name)
        if name == "get_store_order_totals":
            return [{"store_id": "store-amz-us", "currency": "USD", "orders": 2, "units": 5, "sales": Decimal("100.00")}]
        if name == "get_profit_breakdown":
            return {"items": []}
        raise AssertionError(f"unexpected tool {name}")

    def fake_verify(*_args, **_kwargs):
        nonlocal scope_checks
        scope_checks += 1

    monkeypatch.setattr(tool_registry, "invoke", fake_invoke)
    monkeypatch.setattr(site_summary, "verify_user_scope", fake_verify)

    db = _fake_db_with_stores()
    user = _fake_user()
    q = "近7天各站点销量和贡献利润"
    period = site_summary.requested(q, {})
    assert period is not None

    # Pre-exhausted budget -> 0 tool calls, read_budget guard trace.
    exhausted = ExecutionBudget(seconds=32.0, max_reads=1)
    exhausted.consume_read()
    with budget_scope(exhausted):
        resp_zero = site_summary.answer(db, user, q, {}, period)
    assert calls == []
    assert resp_zero.answer_status == "clarify"
    assert resp_zero.missing_items == ["有效订单", "贡献利润"]
    assert any(s.node == "budget_guard" and "read_budget" in s.summary for s in resp_zero.graph_trace)

    # Exactly 1 read remaining -> orders run, profit skipped with partial + scope recheck.
    one_left = ExecutionBudget(seconds=32.0, max_reads=1)
    with budget_scope(one_left):
        resp_one = site_summary.answer(db, user, q, {}, period)
    assert calls == ["get_store_order_totals"]
    assert scope_checks == 1
    assert resp_one.answer_status == "partial"
    assert resp_one.missing_items == ["贡献利润"]
    assert any("只读查询上限" in n for n in resp_one.limitations)
    assert any(s.node == "budget_guard" and "read_budget" in s.summary for s in resp_one.graph_trace)
    assert not any("未查到本期财务流水" in n for n in resp_one.limitations)


def test_r7_p1_site_summary_scope_change_discards_retained_orders(monkeypatch):
    monkeypatch.setattr(
        tool_registry,
        "invoke",
        lambda name, **_kw: [{"store_id": "store-amz-us", "currency": "USD", "orders": 1, "units": 1, "sales": Decimal("10.00")}],
    )

    def revoke(*_args, **_kwargs):
        raise PermissionError("授权已变化")

    monkeypatch.setattr(site_summary, "verify_user_scope", revoke)

    q = "近7天各站点销量和贡献利润"
    period = site_summary.requested(q, {})
    one_left = ExecutionBudget(seconds=32.0, max_reads=1)
    with budget_scope(one_left):
        with pytest.raises(PermissionError):
            site_summary.answer(_fake_db_with_stores(), _fake_user(), q, {}, period)


# ---------------------------------------------------------------------------
# 4. _combine SKU-prefixed missing_items & timeout vs budget attribution
# ---------------------------------------------------------------------------


def test_r7_p1_combine_preserves_distinct_sku_missing_items():
    r_a100 = _resp(
        answer_status="partial",
        summary="【演示数据】SKU-A100 可用库存 5 件",
        evidence=[{"source_type": "domain_tool", "source_id": "get_sku_inventory", "metric": "SKU-A100@FBA-US-ONT8 可用库存", "value": 5}],
        missing_items=["广告数据（查询超时或服务暂不可用）"],
    )
    r_a300 = _resp(
        answer_status="partial",
        summary="【演示数据】SKU-A300 可用库存 18 件",
        evidence=[{"source_type": "domain_tool", "source_id": "get_sku_inventory", "metric": "SKU-A300@FBA-US-ONT8 可用库存", "value": 18}],
        missing_items=["广告数据（查询超时或服务暂不可用）"],
    )
    combined = orchestrator._combine([r_a100, r_a300])
    assert combined.missing_items == [
        "SKU-A100 · 广告数据（查询超时或服务暂不可用）",
        "SKU-A300 · 广告数据（查询超时或服务暂不可用）",
    ]

    # Explicit sku_labels also apply when a part has no evidence; already-tagged items are not doubled.
    r_empty = _resp(answer_status="partial", missing_items=["广告数据（前项超时未查询）", "SKU-A300 利润数据"])
    combined_explicit = orchestrator._combine([r_a100, r_empty], sku_labels=["SKU-A100", "SKU-A300"])
    assert combined_explicit.missing_items == [
        "SKU-A100 · 广告数据（查询超时或服务暂不可用）",
        "SKU-A300 · 广告数据（前项超时未查询）",
        "SKU-A300 利润数据",
    ]


def test_r7_p1_classify_guard_stop_distinguishes_tool_timeout_from_budgets():
    tool_timeout_trace = [
        GraphStepTrace(node="tool:get_sku_inventory", status="ok", summary="ok"),
        GraphStepTrace(node="tool:get_ad_metrics", status="timeout", summary="工具查询超时或暂不可用，已保留已完成事实"),
    ]
    assert orchestrator._classify_guard_stop(tool_timeout_trace) == ("tool_timeout", "工具调用超时或暂不可用")

    time_budget_trace = [
        GraphStepTrace(node="tool:get_sku_inventory", status="ok", summary="ok"),
        GraphStepTrace(node="tool:get_ad_metrics", status="timeout", summary="已达到本轮时间预算，未启动该项工具读取"),
    ]
    assert orchestrator._classify_guard_stop(time_budget_trace) == ("time_budget", "已达到本轮时间预算")

    read_budget_trace = [
        GraphStepTrace(node="budget_guard", status="fallback", summary="已达到本轮最多 4 项只读查询上限（read_budget）"),
    ]
    assert orchestrator._classify_guard_stop(read_budget_trace) == ("read_budget", "已达到本轮只读查询上限")

    model_budget_trace = [
        GraphStepTrace(node="budget_guard", status="fallback", summary="已达到本轮模型调用上限（model_budget）"),
    ]
    assert orchestrator._classify_guard_stop(model_budget_trace) == ("model_budget", "已达到本轮模型调用上限")

    assert orchestrator._classify_guard_stop([GraphStepTrace(node="tool:get_sku_inventory", status="ok", summary="ok")]) is None


# ---------------------------------------------------------------------------
# 5. Stage 0 wrap-up: colloquial Top N limit extraction (R7-N03)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,view,base_sql,expected_sort,expected_limit,expected_dim",
    [
        (
            "美国站最近7天销量最高的三个SKU",
            SALES,
            "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC",
            "desc",
            3,
            "sku",
        ),
        (
            "广告花费最多的三个SKU",
            ADS,
            "SELECT sku, store, currency, attribution_window, SUM(spend) FROM ads "
            "GROUP BY sku, store, currency, attribution_window ORDER BY SUM(spend) DESC",
            "desc",
            3,
            "sku",
        ),
        (
            "可用库存最低的2个仓库",
            INVENTORY,
            "SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse ORDER BY SUM(available) ASC",
            "asc",
            2,
            "warehouse",
        ),
    ],
)
def test_stage0_r7_n03_colloquial_top_n_validation(
    text: str,
    view,
    base_sql: str,
    expected_sort: str,
    expected_limit: int,
    expected_dim: str,
):
    spec = extract_sql_spec(text, view_override=view.name)
    assert spec["sort"] == expected_sort
    assert spec["limit"] == expected_limit
    assert expected_dim in spec["dimensions"]

    ok_exact, reasons_exact = validate_sql_against_goal(
        text, _compile(view, f"{base_sql} LIMIT {expected_limit}"), view_name=view.name
    )
    assert ok_exact, reasons_exact

    ok_wrong_limit, reasons_wrong = validate_sql_against_goal(
        text, _compile(view, f"{base_sql} LIMIT 10"), view_name=view.name
    )
    assert not ok_wrong_limit and any(f"前 {expected_limit} 名" in r for r in reasons_wrong), reasons_wrong

    ok_no_limit, reasons_no_limit = validate_sql_against_goal(
        text, _compile(view, base_sql), view_name=view.name
    )
    assert not ok_no_limit and any(f"前 {expected_limit} 名" in r for r in reasons_no_limit), reasons_no_limit


def test_stage0_r7_n03_a05_and_singular_extreme_unchanged():
    a05_q = "美国站近7天按 SKU 汇总销量"
    a05_base = "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC"
    assert extract_sql_spec(a05_q, view_override="sales")["limit"] is None
    for bad_limit in (1, 3):
        ok, reasons = validate_sql_against_goal(
            a05_q, _compile(SALES, f"{a05_base} LIMIT {bad_limit}"), view_name="sales"
        )
        assert not ok and any("未要求条数限制" in r for r in reasons), (bad_limit, reasons)

    # Full R7-N03 sentence yields two independent goals with limit=3 and sort="desc".
    n03_goals = extract_clause_goals(
        "美国站最近7天销量最高的三个SKU和广告花费最多的三个SKU分别是谁？",
        branch="main",
    )
    assert len(n03_goals) == 2
    assert [(g.sql_view, g.sql_sort, g.sql_limit) for g in n03_goals] == [
        ("sales", "desc", 3),
        ("ads", "desc", 3),
    ]

    # Singular extreme queries keep limit=None and still allow LIMIT None / LIMIT 1.
    for q in ("哪个店铺贡献利润最高？", "美国站最近7天哪款商品销量最高"):
        assert extract_sql_spec(q)["limit"] is None
