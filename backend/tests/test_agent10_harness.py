"""Unit and execution-flow tests for the Agent 10 Harness runtime (Window A)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.ai import meter
from app.ai.copilot import intent, orchestrator
from app.ai.copilot.observations import project_observations
from app.ai.copilot.planning import sku_codes
from app.ai.copilot.task_plan import MAX_READS, Plan, Task
from app.ai.runtime import (
    ExecutionBudget,
    HarnessRunner,
    ReadDeduplicator,
    build_read_signature,
    is_fixed_condition_plan,
    verify_user_scope,
)
from app.ai.schemas import AIScenarioResponse, GraphStepTrace
from app.core.config import settings
from app.core.security import MODULES, UserContext


def _user(**overrides) -> UserContext:
    base = dict(
        user_id="u-admin",
        username="admin",
        display_name="管理员",
        role="admin",
        allowed_store_ids=("*",),
        allowed_warehouse_ids=("*",),
        allowed_modules=MODULES,
        allowed_actions=("final",),
        explicit_identity=True,
    )
    base.update(overrides)
    return UserContext(**base)


def _resp(
    summary: str = "【演示数据】核对完成",
    *,
    route: str = "erp_cross_domain",
    answer_status: str = "answered",
    success: bool = True,
    stock_levels: list[dict] | None = None,
    missing_items: list[str] | None = None,
    trace_node: str = "tool:get_sku_inventory",
) -> AIScenarioResponse:
    return AIScenarioResponse(
        scenario="global_copilot",
        agent_id="Agent 10",
        owner="core",
        route=route,
        answer_status=answer_status,
        success=success,
        summary=summary,
        data_as_of="2026-12-11",
        model_used="local-verified-facts",
        stock_levels=stock_levels or [],
        missing_items=missing_items or [],
        graph_trace=[GraphStepTrace(node=trace_node, summary="ok")],
    )


def _stock_row(cover_days, *, sku="SKU-A100", wh="FBA-US-ONT8", available=18, inbound=0):
    return {
        "sku_code": sku,
        "warehouse_code": wh,
        "available": available,
        "inbound": inbound,
        "cover_days": cover_days,
        "stock_pool": "B_FBA",
    }


def _condition_plan_action():
    return orchestrator.Action.model_validate(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "stock", "quote": "SKU-A100 美西仓库存"},
                {"id": 2, "tool": "restock", "quote": "测算补货", "gate": 1},
                {"id": 3, "tool": "sales", "quote": "查近 14 天销量", "gate": 1},
            ],
            "next": 1,
        }
    )


def test_execution_budget_shares_active_meter_and_enforces_time_and_read_caps(monkeypatch):
    now = [100.0]
    budget = ExecutionBudget(seconds=10.0, max_reads=2, clock=lambda: now[0])
    assert budget.remaining_seconds() == pytest.approx(10.0)
    assert budget.call_timeout(8.0) == pytest.approx(8.0)
    assert not budget.time_exhausted()

    now[0] = 109.7
    assert budget.time_exhausted()
    ok, code, _ = budget.can_ask()
    assert not ok and code == "time_budget"

    # Active meter.Request is observed without being replaced or re-initialized.
    now[0] = 101.0
    monkeypatch.setattr(settings, "model_budget_calls", 2)
    req = meter.Request("global_copilot")
    req.calls = 2
    token = meter.active.set(req)
    try:
        assert budget.active_meter() is req
        assert budget.model_calls_used() == 2
        ok, code, _ = budget.can_ask(mark_blocked=True)
        assert not ok and code == "model_budget" and req.blocked is True
    finally:
        meter.active.reset(token)

    assert budget.consume_read() == 1
    assert budget.consume_read() == 2
    assert budget.reads_exhausted()
    with pytest.raises(RuntimeError):
        budget.consume_read()


def test_read_signature_separates_scope_warehouse_store_window_and_filters():
    admin = _user()
    ops = _user(user_id="u-us-ops", role="operator", allowed_store_ids=("store-amz-us",))
    base = {"question": "SKU-A100 库存", "sku_code": "SKU-A100", "store_id": "store-amz-us", "warehouse_id": "wh-fba-us"}

    sig_base = build_read_signature(admin, "stock", base)
    # Whitespace/case normalization of equivalent input matches.
    assert build_read_signature(admin, "stock", {**base, "question": "SKU-A100   库存", "sku_code": "sku-a100"}) == sig_base
    # Session id does not prevent request-local dedupe.
    assert build_read_signature(admin, "stock", {**base, "session_id": "s1"}) == sig_base

    # Distinct warehouse, store, window, SKU, query_mode, extra filter, tool, or user scope must never collide.
    variants = [
        (admin, "stock", {**base, "warehouse_id": "wh-fba-uk"}),
        (admin, "stock", {**base, "store_id": "store-amz-uk"}),
        (admin, "stock", {**base, "sales_window_days": 14}),
        (admin, "stock", {**base, "sales_window_days": 7}),
        (admin, "stock", {**base, "sku_code": "SKU-A300"}),
        (admin, "stock", {**base, "query_mode": "nl2sql"}),
        (admin, "stock", {**base, "extra": {"risk": "缺货风险"}}),
        (admin, "stock", {**base, "extra": {"risk": "高库龄"}}),
        (admin, "sales", base),
        (ops, "stock", base),
    ]
    seen = {sig_base}
    for actor, tool, args in variants:
        sig = build_read_signature(actor, tool, args)
        assert sig not in seen
        seen.add(sig)


def test_execute_read_enforces_allowlist_identity_guard_dedupe_and_permission_propagation():
    user = _user()
    runner = HarnessRunner(budget=ExecutionBudget(seconds=10.0, max_reads=2), allowed_readers={"stock", "sales"})
    calls = []

    def run_tool(args):
        calls.append(args)
        return _resp()

    # Non-allowlisted / write tool is blocked without executing.
    blocked_tool = runner.execute_read(
        db=None, user=user, step_id=1, tool="create_purchase_order", args={"question": "下单"},
        execute_fn=run_tool, verify_scope_fn=lambda: None,
    )
    assert blocked_tool.status == "blocked" and not calls

    # Identity injection in args is blocked without executing.
    blocked_id = runner.execute_read(
        db=None, user=user, step_id=1, tool="stock", args={"question": "库存", "role": "admin"},
        execute_fn=run_tool, verify_scope_fn=lambda: None,
    )
    assert blocked_id.status == "blocked" and not calls

    # First read executes; identical second read is skipped as duplicate.
    args = {"question": "SKU-A100 库存", "sku_code": "SKU-A100", "warehouse_id": "wh-fba-us"}
    first = runner.execute_read(
        db=None, user=user, step_id=1, tool="stock", args=args,
        execute_fn=run_tool, verify_scope_fn=lambda: None,
    )
    dup = runner.execute_read(
        db=None, user=user, step_id=2, tool="stock", args=args,
        execute_fn=run_tool, verify_scope_fn=lambda: None,
    )
    assert first.status == "ok" and dup.status == "duplicate" and len(calls) == 1
    assert runner.dedupe.duplicates == 1 and runner.budget.reads_used == 1

    # PermissionError is always re-raised, never swallowed.
    with pytest.raises(PermissionError, match="无权"):
        runner.execute_read(
            db=None, user=user, step_id=3, tool="sales", args={"question": "英国站销量"},
            execute_fn=lambda _: (_ for _ in ()).throw(PermissionError("无权查询")),
            verify_scope_fn=lambda: None,
        )
    assert runner.stop is not None and runner.stop.code == "permission_denied"


@pytest.mark.parametrize(
    ("cover_days", "expected_branch", "expected_status", "expected_stop"),
    [
        (3.4, "restock", "answered", "completed"),
        (7.0, "sales", "answered", "completed"),
        (10.5, "sales", "answered", "completed"),
        (None, None, "partial", "condition_unknown"),
    ],
)
def test_fixed_condition_plan_skips_redundant_model_calls_and_rechecks_scope(
    cover_days, expected_branch, expected_status, expected_stop
):
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    user = _user()
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    runner = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)
    ask_calls = 0
    scope_checks = 0
    executed = []

    def ask_fn(payload, timeout):
        nonlocal ask_calls
        ask_calls += 1
        pytest.fail("纯固定条件计划不应触发多余的下一步模型调用")

    def verify_scope():
        nonlocal scope_checks
        scope_checks += 1

    def execute_fn(args, selection):
        tool_name, _ = selection
        executed.append((tool_name, args))
        if tool_name == "stock":
            return _resp("【演示数据】库存结果", stock_levels=[_stock_row(cover_days)], trace_node="tool:get_sku_inventory")
        if tool_name == "restock":
            return _resp("【演示数据】补货测算结果", trace_node="tool:get_replenishment_calculation")
        return _resp("【演示数据】近14天销量结果", trace_node="tool:get_sku_sales_metrics")

    outcome = runner.run_planned(
        db=None,
        user=user,
        params={"question": q},
        plan=plan,
        payload={"question": q, "history": [], "observations": []},
        first_action=_condition_plan_action(),
        model="mock:local-test",
        ask_fn=ask_fn,
        execute_fn=execute_fn,
        observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference,
        recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine,
        combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local,
        sku_codes_fn=sku_codes,
        verify_scope_fn=verify_scope,
        on_preview=lambda _: None,
    )

    assert ask_calls == 0
    assert outcome.stop.code == expected_stop
    assert outcome.response.answer_status == expected_status
    assert outcome.audit is not None and outcome.audit.stop_code == expected_stop
    assert any(step.node == "harness_summary" and expected_stop in step.summary for step in outcome.response.graph_trace)
    assert [tool for tool, _ in executed] == (["stock", expected_branch] if expected_branch else ["stock"])
    if expected_branch == "sales":
        assert "14" in executed[1][1]["question"] and "7" not in executed[1][1]["question"]
        assert outcome.audit.auto_advances == 1 and outcome.audit.auto_finishes == 1
        assert outcome.audit.read_attempts == 2 and outcome.audit.tool_calls == 0
        assert scope_checks == 2
    elif expected_branch == "restock":
        assert outcome.audit.auto_advances == 1 and outcome.audit.auto_finishes == 1
        assert outcome.audit.read_attempts == 2 and outcome.audit.tool_calls == 0
        assert scope_checks == 2
    else:
        assert outcome.audit.auto_advances == 0 and outcome.audit.auto_finishes == 1
        assert outcome.audit.read_attempts == 1 and outcome.audit.tool_calls == 0
        assert scope_checks == 1
        assert all(step.status == "blocked" for step in outcome.response.copilot_plan[1:])


def test_fixed_condition_auto_advance_stops_immediately_when_scope_changes():
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    user = _user()
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    runner = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)
    executed = []

    def execute_fn(args, selection):
        executed.append(selection[0])
        return _resp("【演示数据】库存结果", stock_levels=[_stock_row(3.4)], trace_node="tool:get_sku_inventory")

    def revoked_scope():
        verify_user_scope(
            object(),
            user,
            load_user=lambda uid, db: replace(user, allowed_warehouse_ids=()),
        )

    with pytest.raises(PermissionError, match="授权已变化"):
        runner.run_planned(
            db=None,
            user=user,
            params={"question": q},
            plan=plan,
            payload={"question": q, "history": [], "observations": []},
            first_action=_condition_plan_action(),
            model="mock:local-test",
            ask_fn=lambda *_: pytest.fail("should fail on scope recheck before asking"),
            execute_fn=execute_fn,
            observe_fn=project_observations,
            sku_reference_fn=orchestrator._sku_reference,
            recoverable_reader_fn=orchestrator._recoverable_reader,
            combine_fn=orchestrator._combine,
            combined_summary_fn=orchestrator._combined_summary,
            local_fn=intent.local,
            sku_codes_fn=sku_codes,
            verify_scope_fn=revoked_scope,
            on_preview=lambda _: None,
        )
    # Branch must NOT execute once authorization changed after step 1.
    assert executed == ["stock"]


def test_non_condition_or_partial_stock_plan_retains_model_calls():
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    plan.update(_condition_plan_action().tasks)
    eligible, stock_id, _ = is_fixed_condition_plan(plan)
    assert eligible and stock_id == 1

    # Partial stock result with missing_items must NOT auto-advance.
    runner = HarnessRunner(budget=ExecutionBudget(seconds=10.0), allowed_readers=orchestrator.READERS)
    plan.outputs[1] = _resp(answer_status="partial", stock_levels=[_stock_row(3.4)], missing_items=["销量样本不足"])
    plan.progress[1].status = "partial"
    ready = plan.ready()
    can_adv, reason = runner.can_auto_advance(plan, ready)
    assert not can_adv and reason

    # Non-condition plan must NOT auto-advance or auto-finish.
    plain_plan = Plan("美国站A100库存和销量", {}, orchestrator.READERS)
    plain_plan.update([Task(id=1, tool="stock", quote="库存"), Task(id=2, tool="sales", quote="销量")])
    assert not is_fixed_condition_plan(plain_plan)[0]


def test_seed_promotion_reuses_first_read_and_preserves_partial_on_timeout():
    q = "A100库存和销量"
    user = _user()
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    runner = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)
    first_result = _resp("【演示数据】A100库存", stock_levels=[_stock_row(3.4)])
    seed_args = {"question": q}
    # Simulate step 1 already executed in _dispatch before replan upgrade.
    runner.dedupe.record(user, "stock", seed_args)
    runner.budget.consume_read()

    executed = []
    scope_checks = 0

    def verify_scope():
        nonlocal scope_checks
        scope_checks += 1

    def execute_fn(args, selection):
        executed.append(selection[0])
        raise TimeoutError("sales reader timeout")

    replan_action = orchestrator.Action.model_validate(
        {
            "tool": "replan",
            "tasks": [{"id": 2, "tool": "sales", "quote": "销量", "after": [1]}],
            "next": 2,
        }
    )
    outcome = runner.run_planned(
        db=None,
        user=user,
        params={"question": q},
        plan=plan,
        payload={"question": q, "history": [], "observations": []},
        first_action=replan_action,
        model="mock:local-test",
        ask_fn=lambda payload, timeout: (orchestrator.Action(tool="finish"), "mock:local-test", ""),
        execute_fn=execute_fn,
        observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference,
        recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine,
        combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local,
        sku_codes_fn=sku_codes,
        verify_scope_fn=verify_scope,
        on_preview=lambda _: None,
        seed=(Task(id=1, tool="stock", quote=q), first_result),
        seed_args=seed_args,
        seed_recorded=True,
    )

    # Step 1 was never re-run; only Step 2 attempted execution and timed out safely.
    assert executed == ["sales"]
    assert runner.budget.reads_used == 2
    assert scope_checks >= 2
    assert outcome.response.answer_status == "partial"
    assert [step.status for step in outcome.response.copilot_plan] == ["answered", "blocked"]
    assert "A100库存" in outcome.response.summary


def test_read_budget_exhaustion_stops_remaining_steps_and_preserves_verified_results():
    q = "列出A100的库存、销量和待办"
    user = _user()
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    runner = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=1), allowed_readers=orchestrator.READERS)
    executed = []

    def execute_fn(args, selection):
        executed.append(selection[0])
        return _resp("【演示数据】A100库存", stock_levels=[_stock_row(5.0)])

    initial = orchestrator.Action.model_validate(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "stock", "quote": "库存"},
                {"id": 2, "tool": "sales", "quote": "销量"},
            ],
            "next": 1,
        }
    )
    outcome = runner.run_planned(
        db=None,
        user=user,
        params={"question": q},
        plan=plan,
        payload={"question": q, "history": [], "observations": []},
        first_action=initial,
        model="mock:local-test",
        ask_fn=lambda payload, timeout: (orchestrator.Action(tool="next", next=2), "mock:local-test", ""),
        execute_fn=execute_fn,
        observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference,
        recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine,
        combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local,
        sku_codes_fn=sku_codes,
        verify_scope_fn=lambda: None,
        on_preview=lambda _: None,
    )

    assert executed == ["stock"]
    assert outcome.stop.code == "read_budget"
    assert outcome.response.answer_status == "partial"
    assert [step.status for step in outcome.response.copilot_plan] == ["answered", "blocked"]


# ---------------------------------------------------------------------------
# P1-01 regressions: strict fixed-condition completeness & semantic matching
# ---------------------------------------------------------------------------


def test_p1_01_composite_branch_missing_restock_keeps_replan_and_reports_partial_if_unresolved():
    q = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就查销量并测算补货。"
    user = _user()
    partial_proposal = orchestrator.Action.model_validate(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "stock", "quote": "SKU-A100 美西仓库存"},
                {"id": 2, "tool": "sales", "quote": "查销量", "gate": 1},
            ],
            "next": 1,
        }
    )

    # Subcase A: model refuses to replan -> Harness must NOT auto-advance/finish and must return partial.
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    runner = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)
    ask_payloads = []
    scripted = [orchestrator.Action(tool="next", next=2), orchestrator.Action(tool="finish")]

    def ask_fn(payload, timeout):
        ask_payloads.append({"uncovered": list(payload["uncovered"]), "ready": list(payload["ready"])})
        return scripted.pop(0), "mock:local-test", ""

    def execute_fn(args, selection):
        if selection[0] == "stock":
            return _resp("【演示数据】库存结果", stock_levels=[_stock_row(3.4)], trace_node="tool:get_sku_inventory")
        return _resp("【演示数据】销量结果", trace_node="tool:get_sku_sales_metrics")

    outcome = runner.run_planned(
        db=None, user=user, params={"question": q}, plan=plan,
        payload={"question": q, "history": [], "observations": []},
        first_action=partial_proposal, model="mock:local-test",
        ask_fn=ask_fn, execute_fn=execute_fn, observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert not is_fixed_condition_plan(plan)[0]
    assert len(ask_payloads) == 2 and "补货" in ask_payloads[0]["uncovered"]
    assert outcome.response.answer_status == "partial"
    assert "补货" in outcome.response.missing_items
    assert outcome.stop.code == "partial_completed"
    assert outcome.audit.auto_advances == 0 and outcome.audit.auto_finishes == 0

    # Subcase B: model replans to add restock -> both sales and restock run and complete cleanly.
    plan_b = Plan(q, {"question": q}, orchestrator.READERS)
    runner_b = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)
    executed_b = []
    scripted_b = [
        orchestrator.Action.model_validate(
            {"tool": "replan", "tasks": [{"id": 3, "tool": "restock", "quote": "测算补货", "gate": 1}], "next": 2}
        ),
        orchestrator.Action(tool="next", next=3),
        orchestrator.Action(tool="finish"),
    ]

    def execute_b(args, selection):
        executed_b.append(selection[0])
        if selection[0] == "stock":
            return _resp("【演示数据】库存结果", stock_levels=[_stock_row(3.4)], trace_node="tool:get_sku_inventory")
        return _resp(f"【演示数据】{selection[0]}结果", trace_node=f"tool:{selection[0]}")

    outcome_b = runner_b.run_planned(
        db=None, user=user, params={"question": q}, plan=plan_b,
        payload={"question": q, "history": [], "observations": []},
        first_action=partial_proposal, model="mock:local-test",
        ask_fn=lambda p, t: (scripted_b.pop(0), "mock:local-test", ""),
        execute_fn=execute_b, observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert executed_b == ["stock", "sales", "restock"]
    assert outcome_b.response.answer_status == "answered"
    assert outcome_b.stop.code == "completed"


def test_p1_01_wrong_tool_missing_window_and_same_tool_branches_are_strictly_checked():
    # 1. Tool mismatch: sales chosen for "测算补货" must NOT be treated as complete/fixed.
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    wrong_tool_plan = Plan(q, {"question": q}, orchestrator.READERS)
    wrong_tool_plan.update(
        [
            Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
            Task(id=2, tool="sales", quote="测算补货", gate=1),
            Task(id=3, tool="sales", quote="查近 14 天销量", gate=1),
        ]
    )
    assert "补货" in wrong_tool_plan.uncovered(include_all_branches=True)
    ok, _, reason = is_fixed_condition_plan(wrong_tool_plan)
    assert not ok and reason

    # 2. Else branch omits time window ("查销量" instead of "查近 14 天销量"): must NOT auto-advance.
    dropped_window_plan = Plan(q, {"question": q}, orchestrator.READERS)
    dropped_window_plan.update(
        [
            Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
            Task(id=3, tool="sales", quote="销量", gate=1),
        ]
    )
    ok, _, reason = is_fixed_condition_plan(dropped_window_plan)
    assert not ok and "时间范围" in reason

    # 3. Same tool ("sales") on both branches with distinct windows: valid when complete, rejected if window dropped.
    q_same = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就查近 7 天销量，否则查近 14 天销量。"
    same_ok = Plan(q_same, {"question": q_same}, orchestrator.READERS)
    same_ok.update(
        [
            Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
            Task(id=2, tool="sales", quote="查近 7 天销量", gate=1),
            Task(id=3, tool="sales", quote="查近 14 天销量", gate=1),
        ]
    )
    assert is_fixed_condition_plan(same_ok)[0]

    q_same_comp = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就查近 7 天销量，否则查近 14 天销量并看广告。"
    same_missing = Plan(q_same_comp, {"question": q_same_comp}, orchestrator.READERS)
    same_missing.update(
        [
            Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
            Task(id=2, tool="sales", quote="查近 7 天销量", gate=1),
            Task(id=3, tool="sales", quote="查近 14 天销量", gate=1),
        ]
    )
    assert "广告" in same_missing.uncovered(include_all_branches=True)
    assert not is_fixed_condition_plan(same_missing)[0]


# ---------------------------------------------------------------------------
# P1-02 regressions: absolute wall-clock deadline enforced across all boundaries
# ---------------------------------------------------------------------------


def test_p1_02_deadline_crossed_after_model_return_or_arg_binding_blocks_new_reads():
    q = "美国站A100库存和销量"
    user = _user()

    # Subcase A: clock crosses deadline while ask_fn is running -> step 2 must NOT start.
    now = [100.0]
    budget = ExecutionBudget(seconds=5.0, max_reads=MAX_READS, clock=lambda: now[0])
    runner = HarnessRunner(budget=budget, allowed_readers=orchestrator.READERS)
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    executed = []

    def ask_crosses_deadline(payload, timeout):
        now[0] = 105.2  # past absolute deadline 105.0
        return orchestrator.Action(tool="next", next=2), "mock:local-test", ""

    def execute_fn(args, selection):
        executed.append(selection[0])
        return _resp("【演示数据】库存结果", stock_levels=[_stock_row(3.4)])

    first = orchestrator.Action.model_validate(
        {
            "tool": "plan",
            "tasks": [{"id": 1, "tool": "stock", "quote": "库存"}, {"id": 2, "tool": "sales", "quote": "销量"}],
            "next": 1,
        }
    )
    outcome = runner.run_planned(
        db=None, user=user, params={"question": q}, plan=plan,
        payload={"question": q, "history": [], "observations": []},
        first_action=first, model="mock:local-test",
        ask_fn=ask_crosses_deadline, execute_fn=execute_fn, observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert executed == ["stock"]
    assert outcome.stop.code == "time_budget"
    assert outcome.response.answer_status == "partial"
    assert outcome.audit.read_attempts == 1 and outcome.audit.tool_calls == 0

    # Subcase B: execute_read directly blocks when time is already exhausted (distinct from read_budget).
    expired_outcome = runner.execute_read(
        db=None, user=user, step_id=3, tool="todos", args={"question": "我的待办"},
        execute_fn=lambda _: pytest.fail("expired time budget must not invoke tool"),
        verify_scope_fn=lambda: None,
    )
    assert expired_outcome.status == "time_budget"

    # Subcase C: round 0 already past deadline -> zero tools invoked, no invalid-plan recovery.
    now_zero = [200.0]
    budget_zero = ExecutionBudget(seconds=1.0, max_reads=MAX_READS, clock=lambda: now_zero[0])
    now_zero[0] = 202.0
    runner_zero = HarnessRunner(budget=budget_zero, allowed_readers=orchestrator.READERS)
    plan_zero = Plan("查一下待办", {"question": "查一下待办"}, orchestrator.READERS)
    out_zero = runner_zero.run_planned(
        db=None, user=user, params={"question": "查一下待办"}, plan=plan_zero,
        payload={"question": "查一下待办", "history": [], "observations": []},
        first_action=orchestrator.Action.model_validate(
            {"tool": "plan", "tasks": [{"id": 1, "tool": "todos", "quote": "不存在的原文"}]}
        ),
        model="mock:local-test",
        ask_fn=lambda *_: pytest.fail("expired budget must not ask"),
        execute_fn=lambda *_: pytest.fail("expired budget must not execute recovery"),
        observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert out_zero.stop.code == "time_budget" and out_zero.audit.read_attempts == 0 and out_zero.audit.tool_calls == 0


# ---------------------------------------------------------------------------
# P2-03 regressions: abnormal stop reconciliation & sanitized audit telemetry
# ---------------------------------------------------------------------------


def test_p2_03_branch_timeout_and_stock_block_never_report_completed_and_sanitize_audit():
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    user = _user(allowed_store_ids=("store-amz-us",), allowed_warehouse_ids=("wh-fba-us",))

    # Subcase A: stock succeeds, auto-advanced restock branch times out -> stop_code == "tool_timeout".
    plan_a = Plan(q, {"question": q}, orchestrator.READERS)
    runner_a = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)

    def exec_timeout(args, selection):
        if selection[0] == "stock":
            return _resp("【演示数据】库存结果", stock_levels=[_stock_row(3.4)], trace_node="tool:get_sku_inventory")
        raise TimeoutError("restock backend timeout")

    out_a = runner_a.run_planned(
        db=None, user=user, params={"question": q}, plan=plan_a,
        payload={"question": q, "history": [], "observations": []},
        first_action=_condition_plan_action(), model="mock:local-test",
        ask_fn=lambda *_: pytest.fail("timeout on pure fixed condition branch should stop cleanly"),
        execute_fn=exec_timeout, observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert out_a.stop.code == "tool_timeout"
    assert out_a.response.answer_status == "partial"
    assert out_a.audit.stop_code == "tool_timeout"
    assert out_a.audit.read_attempts == 2 and out_a.audit.tool_calls == 0 and out_a.audit.timeout_attempts == 1
    assert out_a.audit.auto_advances == 1 and out_a.audit.auto_finishes == 0
    trace_dump = " ".join(s.summary for s in out_a.response.graph_trace)
    assert "停止原因=tool_timeout" in trace_dump
    assert "已完成所有" not in trace_dump
    # Ensure no internal signature, raw user grants, or scope_key leak into trace or audit dict.
    for forbidden in ("allowed_store_ids", "allowed_warehouse_ids", "store-amz-us", "wh-fba-us", "signature"):
        assert forbidden not in str(out_a.audit.as_dict())
        assert forbidden not in trace_dump

    # Subcase B: stock itself blocked by ValueError -> stop_code == "tool_error", NOT "completed".
    plan_b = Plan(q, {"question": q}, orchestrator.READERS)
    runner_b = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)

    def exec_stock_blocked(args, selection):
        raise ValueError("仓库与当前选择不一致。")

    out_b = runner_b.run_planned(
        db=None, user=user, params={"question": q}, plan=plan_b,
        payload={"question": q, "history": [], "observations": []},
        first_action=_condition_plan_action(), model="mock:local-test",
        ask_fn=lambda *_: pytest.fail("blocked stock on pure fixed condition plan should stop cleanly"),
        execute_fn=exec_stock_blocked, observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert out_b.stop.code == "tool_error"
    assert out_b.response.answer_status == "clarify"
    assert out_b.audit.stop_code == "tool_error" and out_b.audit.auto_finishes == 0
    assert any(s.node == "harness_summary" and "tool_error" in s.summary for s in out_b.response.graph_trace)


# ---------------------------------------------------------------------------
# V3.0 Round 3 regressions: structured time parameters, multi-goal completeness,
# ContextVar budget propagation, and real ToolRegistry invocation accounting
# ---------------------------------------------------------------------------


def test_r3_task1_condition_plan_separates_stock_window_threshold_branch_window_and_restock_target():
    from app.ai.schemas import StockMetric

    user = _user()

    # 1. Stock gate uses 14d lookback window while condition threshold is 7d; restock does not inherit either.
    q1 = "查A100美西仓按近14天销量计算的库存覆盖，如果不足7天就测算补货。"
    p1 = Plan(q1, {"question": q1}, orchestrator.READERS)
    p1.update(
        [
            Task(id=1, tool="stock", quote="A100美西仓按近14天销量计算的库存覆盖"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
        ]
    )
    assert is_fixed_condition_plan(p1)[0]
    stock_args = p1.arguments(p1.tasks[1], orchestrator._sku_reference, None, user)
    assert stock_args["sku_code"] == "SKU-A100"
    assert stock_args["warehouse_id"] == "wh-fba-us"
    assert stock_args["sales_window_days"] == 14
    assert stock_args["_stock_metric"] is StockMetric.COVERAGE_DAYS
    assert stock_args["_stock_window_source"] == "question"

    # Week phrasing ("过去两周") aligns identically with Window B's parse_stock_window.
    q_week = "查A100美西仓按过去两周销量算的库存覆盖，如果不足7天就测算补货。"
    p_week = Plan(q_week, {"question": q_week}, orchestrator.READERS)
    p_week.update(
        [
            Task(id=1, tool="stock", quote="A100美西仓按过去两周销量算的库存覆盖"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
        ]
    )
    assert is_fixed_condition_plan(p_week)[0]
    week_args = p_week.arguments(p_week.tasks[1], orchestrator._sku_reference, None, user)
    assert week_args["sales_window_days"] == 14 and week_args["_stock_window_source"] == "question"

    p1.outputs[1] = _resp(stock_levels=[_stock_row(5.0)])
    p1.codes[1] = "SKU-A100"
    restock_args = p1.arguments(p1.tasks[2], orchestrator._sku_reference, None, user)
    assert restock_args["sku_code"] == "SKU-A100"
    assert "sales_window_days" not in restock_args
    assert "target_cover_days" not in restock_args
    assert "_stock_window_source" not in restock_args

    # 2. Unsupported 14-day restock target MUST clarify instead of silently running 30 days.
    q2 = "查A100美西仓库存，如果覆盖不足7天，就测算14天的补货量。"
    p2 = Plan(q2, {"question": q2}, orchestrator.READERS)
    p2.update(
        [
            Task(id=1, tool="stock", quote="A100美西仓库存"),
            Task(id=2, tool="restock", quote="测算14天的补货量", gate=1),
        ]
    )
    stock_args2 = p2.arguments(p2.tasks[1], orchestrator._sku_reference, None, user)
    assert "sales_window_days" not in stock_args2
    p2.outputs[1] = _resp(stock_levels=[_stock_row(3.4)])
    p2.codes[1] = "SKU-A100"
    with pytest.raises(ValueError, match="30 天"):
        p2.arguments(p2.tasks[2], orchestrator._sku_reference, None, user)

    # 3. Stock 14d window and else-branch 7d sales window remain strictly isolated.
    q3 = "查A100美西仓按近14天销量计算的库存覆盖，如果不足7天就测算补货，否则查近7天销量。"
    p3 = Plan(q3, {"question": q3}, orchestrator.READERS)
    p3.update(
        [
            Task(id=1, tool="stock", quote="A100美西仓按近14天销量计算的库存覆盖"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
            Task(id=3, tool="sales", quote="查近7天销量", gate=1),
        ]
    )
    assert p3.arguments(p3.tasks[1], orchestrator._sku_reference, None, user)["sales_window_days"] == 14
    p3.outputs[1] = _resp(stock_levels=[_stock_row(10.0)])
    p3.codes[1] = "SKU-A100"
    sales_args3 = p3.arguments(p3.tasks[3], orchestrator._sku_reference, None, user)
    assert sales_args3["sales_window_days"] == 7 and "近7天" in sales_args3["question"]

    # 4. Page vs question window conflict and unsupported stock window (21d) both raise ValueError.
    p_conflict = Plan(q1, {"question": q1, "sales_window_days": 7}, orchestrator.READERS)
    p_conflict.update(
        [
            Task(id=1, tool="stock", quote="A100美西仓按近14天销量计算的库存覆盖"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
        ]
    )
    with pytest.raises(ValueError, match="7、14 或 30 天"):
        p_conflict.arguments(p_conflict.tasks[1], orchestrator._sku_reference, None, user)

    q_bad = "查A100美西仓按近21天销量计算的库存覆盖，如果不足7天就测算补货。"
    p_bad = Plan(q_bad, {"question": q_bad}, orchestrator.READERS)
    p_bad.update(
        [
            Task(id=1, tool="stock", quote="A100美西仓按近21天销量计算的库存覆盖"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
        ]
    )
    with pytest.raises(ValueError, match="7、14 或 30 天"):
        p_bad.arguments(p_bad.tasks[1], orchestrator._sku_reference, None, user)


def test_r3_task2_same_tool_multiple_windows_and_targets_checked_even_on_finish():
    q = "查A100美西仓库存，如果覆盖不足7天，就查近7天销量和近14天销量。"
    user = _user()
    partial_first = orchestrator.Action.model_validate(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "stock", "quote": "A100美西仓库存"},
                {"id": 2, "tool": "sales", "quote": "查近7天销量", "gate": 1},
            ],
            "next": 1,
        }
    )

    # Subcase A: model skips 14d sales and returns `finish` -> MUST return partial with "近14天销量" missing!
    plan_a = Plan(q, {"question": q}, orchestrator.READERS)
    runner_a = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)
    scripted_a = [orchestrator.Action(tool="next", next=2), orchestrator.Action(tool="finish")]
    prompts_a = []

    def ask_a(payload, timeout):
        prompts_a.append(list(payload["uncovered"]))
        return scripted_a.pop(0), "mock:local-test", ""

    def exec_a(args, selection):
        if selection[0] == "stock":
            return _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
        return _resp(f"【演示数据】近{args.get('sales_window_days')}天销量", trace_node="tool:get_sku_sales_metrics")

    out_a = runner_a.run_planned(
        db=None, user=user, params={"question": q}, plan=plan_a,
        payload={"question": q, "history": [], "observations": []},
        first_action=partial_first, model="mock:local-test",
        ask_fn=ask_a, execute_fn=exec_a, observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert not is_fixed_condition_plan(plan_a)[0]
    assert any("14" in item for item in prompts_a[0])
    assert out_a.response.answer_status == "partial"
    assert any("14" in item for item in out_a.response.missing_items)
    assert out_a.stop.code == "partial_completed"

    # Subcase B: model replans to add 14d sales -> 7d sales is NOT re-run; both windows execute and finish answered.
    plan_b = Plan(q, {"question": q}, orchestrator.READERS)
    runner_b = HarnessRunner(budget=ExecutionBudget(seconds=20.0, max_reads=MAX_READS), allowed_readers=orchestrator.READERS)
    sales_windows_seen = []
    scripted_b = [
        orchestrator.Action(tool="next", next=2),
        orchestrator.Action.model_validate(
            {"tool": "replan", "tasks": [{"id": 3, "tool": "sales", "quote": "近14天销量", "gate": 1}], "next": 3}
        ),
        orchestrator.Action(tool="finish"),
    ]

    def exec_b(args, selection):
        if selection[0] == "stock":
            return _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
        sales_windows_seen.append(args.get("sales_window_days"))
        return _resp(f"【演示数据】近{args.get('sales_window_days')}天销量", trace_node="tool:get_sku_sales_metrics")

    out_b = runner_b.run_planned(
        db=None, user=user, params={"question": q}, plan=plan_b,
        payload={"question": q, "history": [], "observations": []},
        first_action=partial_first, model="mock:local-test",
        ask_fn=lambda p, t: (scripted_b.pop(0), "mock:local-test", ""),
        execute_fn=exec_b, observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference, recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine, combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local, sku_codes_fn=sku_codes, verify_scope_fn=lambda: None, on_preview=lambda _: None,
    )
    assert sales_windows_seen == [7, 14]
    assert out_b.response.answer_status == "answered"
    assert out_b.stop.code == "completed"

    # Subcase C: same tool with two distinct warehouses — completing only one leaves the second uncovered.
    q_wh = "查 SKU-A100 美西仓库存，再查 SKU-A100 深圳仓库存"
    p_wh = Plan(q_wh, {"question": q_wh}, orchestrator.READERS)
    p_wh.update([Task(id=1, tool="stock", quote="SKU-A100 美西仓库存")])
    missing_wh = p_wh.uncovered()
    assert any("深圳仓" in item for item in missing_wh)


def test_r3_task3_contextvar_budget_scope_clamping_cleanup_and_checked_json_guard():
    from app.ai.copilot import checked_json
    from app.ai.runtime import budget_scope, clamp_remaining_seconds, get_active_budget

    assert get_active_budget() is None
    now = [100.0]
    root = ExecutionBudget(seconds=4.0, max_reads=3, clock=lambda: now[0])

    with pytest.raises(RuntimeError, match="boom"):
        with budget_scope(root):
            assert get_active_budget() is root
            assert clamp_remaining_seconds(12.0) == pytest.approx(4.0)
            now[0] = 103.8
            assert root.time_exhausted()
            val, model, issue = checked_json.generate(
                None,
                _user(),
                invoke=lambda *a, **kw: pytest.fail("expired root budget must block checked_json invoke"),
                system="sys",
                payload={"q": "x"},
                stage="test",
                parse=lambda raw: raw,
                timeouts=(12, 10),
            )
            assert val is None and model is None and issue == "budget_exhausted"
            raise RuntimeError("boom")

    # ContextVar is always reset cleanly even after exceptions.
    assert get_active_budget() is None


def test_r3_task4_tool_tracker_thread_isolation_exception_counts_and_registry_hook():
    from concurrent.futures import ThreadPoolExecutor

    from app.ai.registry import ToolRegistry
    from app.ai.runtime import ToolCallTracker, get_active_tool_tracker, tool_tracker_scope

    reg = ToolRegistry()

    @reg.register(name="t_ok", owner="test", domain="inventory", description="ok")
    def _ok(db, user, **kw):
        return {"ok": True}

    @reg.register(name="t_timeout", owner="test", domain="inventory", description="timeout")
    def _timeout(db, user, **kw):
        raise TimeoutError("slow")

    @reg.register(name="t_deny", owner="test", domain="inventory", description="deny")
    def _deny(db, user, **kw):
        raise PermissionError("forbidden")

    @reg.register(name="t_err", owner="test", domain="inventory", description="err")
    def _err(db, user, **kw):
        raise ValueError("bad")

    user = _user()
    # Without active tracker, existing callers run normally with zero overhead.
    assert get_active_tool_tracker() is None
    assert reg.invoke("t_ok", db=None, user=user) == {"ok": True}

    def worker(n_ok: int):
        with tool_tracker_scope() as tracker:
            for _ in range(n_ok):
                reg.invoke("t_ok", db=None, user=user)
            with pytest.raises(TimeoutError):
                reg.invoke("t_timeout", db=None, user=user)
            with pytest.raises(PermissionError):
                reg.invoke("t_deny", db=None, user=user)
            with pytest.raises(ValueError):
                reg.invoke("t_err", db=None, user=user)
            return tracker.snapshot()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker, 2)
        f2 = pool.submit(worker, 4)
        s1, s2 = f1.result(), f2.result()

    assert s1 == {"total_calls": 5, "succeeded_calls": 2, "failed_calls": 1, "timeout_calls": 1, "denied_calls": 1}
    assert s2 == {"total_calls": 7, "succeeded_calls": 4, "failed_calls": 1, "timeout_calls": 1, "denied_calls": 1}
    assert get_active_tool_tracker() is None

    # Verify HarnessAudit separates scheduled_steps, read_attempts, and real tool_calls.
    tracker = ToolCallTracker()
    with tool_tracker_scope(tracker):
        runner = HarnessRunner(budget=ExecutionBudget(seconds=10.0), allowed_readers={"stock"}, tool_tracker=tracker)
        runner.execute_read(
            db=None,
            user=user,
            step_id=1,
            tool="stock",
            args={"question": "SKU-A100 库存"},
            execute_fn=lambda _: (reg.invoke("t_ok", db=None, user=user), reg.invoke("t_ok", db=None, user=user), _resp())[2],
            verify_scope_fn=lambda: None,
        )
        audit = runner.audit_snapshot()
        assert audit.scheduled_steps == 1
        assert audit.read_attempts == 1
        assert audit.tool_calls == 2
        assert "读取尝试 1 次，实际业务工具调用 2 次" in audit.to_trace(answer_status="answered").summary


# ---------------------------------------------------------------------------
# Round 4 unit regressions (#01-#05, #19, #20-#23)
# ---------------------------------------------------------------------------


def test_r4_01_to_04_sales_window_and_restock_target_isolation():
    from app.ai.runtime.goals import clause_domains, extract_restock_target_days, has_unparseable_restock_target

    # #01: "查近14天销量并测算补货" — 14d belongs ONLY to sales, restock uses default 30d/7d cleanly.
    q_mix = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就查近 14 天销量并测算补货。"
    plan_mix = Plan(q_mix, {"question": q_mix}, orchestrator.READERS)
    plan_mix.update(
        [
            Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
            Task(id=2, tool="sales", quote="查近 14 天销量", gate=1),
            Task(id=3, tool="restock", quote="测算补货", gate=1),
        ]
    )
    plan_mix.outputs[1] = _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
    plan_mix.progress[1].status = "answered"
    plan_mix.codes[1] = "SKU-A100"

    sales_args = plan_mix.arguments(plan_mix.tasks[2], orchestrator._sku_reference, None, _user())
    assert sales_args["sales_window_days"] == 14
    restock_args = plan_mix.arguments(plan_mix.tasks[3], orchestrator._sku_reference, None, _user())
    assert restock_args["sku_code"] == "SKU-A100"
    assert "sales_window_days" not in restock_args
    assert "target_cover_days" not in restock_args

    # #02-#04: three unsupported 14d restock phrasings (including shortened model quote "测算补货").
    for branch_text, quote in (
        ("测算14天的补货量", "测算14天的补货量"),
        ("测算补货，目标是14天", "测算补货"),
        ("测算补货，目标覆盖天数为14天", "测算补货"),
        ("测算补货，目标是两周", "测算补货"),
    ):
        assert extract_restock_target_days(branch_text) == [14]
        assert set(clause_domains(branch_text)) == {"restock"}  # never creates phantom "stock" goal
        q_t = f"查 SKU-A100 美西仓库存，如果覆盖不足 7 天就{branch_text}。"
        p_t = Plan(q_t, {"question": q_t}, orchestrator.READERS)
        p_t.update(
            [
                Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
                Task(id=2, tool="restock", quote=quote, gate=1),
            ]
        )
        p_t.outputs[1] = _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
        p_t.progress[1].status = "answered"
        p_t.codes[1] = "SKU-A100"
        with pytest.raises(ValueError, match="仅支持目标覆盖 30 天"):
            p_t.arguments(p_t.tasks[2], orchestrator._sku_reference, None, _user())

    # Unparseable explicit target ("目标覆盖半个月") must clarify rather than silently defaulting to 30d.
    assert has_unparseable_restock_target("测算补货，目标覆盖半个月")
    q_ambig = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就测算补货，目标覆盖半个月。"
    p_ambig = Plan(q_ambig, {"question": q_ambig}, orchestrator.READERS)
    p_ambig.update(
        [
            Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
        ]
    )
    p_ambig.outputs[1] = _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
    p_ambig.progress[1].status = "answered"
    p_ambig.codes[1] = "SKU-A100"
    with pytest.raises(ValueError, match="目标覆盖天数"):
        p_ambig.arguments(p_ambig.tasks[2], orchestrator._sku_reference, None, _user())

    # Legal explicit 30d target succeeds cleanly.
    q_30 = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就测算补货，目标覆盖天数为30天。"
    p_30 = Plan(q_30, {"question": q_30}, orchestrator.READERS)
    p_30.update(
        [
            Task(id=1, tool="stock", quote="SKU-A100 美西仓库存"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
        ]
    )
    p_30.outputs[1] = _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
    p_30.progress[1].status = "answered"
    p_30.codes[1] = "SKU-A100"
    args_30 = p_30.arguments(p_30.tasks[2], orchestrator._sku_reference, None, _user())
    assert args_30["target_cover_days"] == 30


def test_r4_05_multi_goal_sql_disambiguation_and_early_finish_verification():
    from app.ai.runtime.goals import extract_clause_goals

    # 1. Distinct SQL views/metrics (sales quantity vs ads spend), same store/period/dim/limit.
    q_two = "美国站近 7 天按 SKU 汇总销量，取前 3 名；美国站近 7 天按 SKU 汇总广告花费，取前 3 名"
    goals = extract_clause_goals(q_two, branch="main")
    assert len(goals) == 2
    assert goals[0].sql_view == "sales" and "quantity" in goals[0].sql_metrics and goals[0].sql_limit == 3
    assert goals[1].sql_view == "ads" and "spend" in goals[1].sql_metrics and goals[1].sql_limit == 3

    runner = HarnessRunner(budget=ExecutionBudget(seconds=20.0), allowed_readers=orchestrator.READERS)
    plan = Plan(q_two, {"question": q_two}, orchestrator.READERS)
    first = orchestrator.Action.model_validate(
        {
            "tool": "plan",
            "tasks": [{"id": 1, "tool": "sql", "quote": "美国站近 7 天按 SKU 汇总销量，取前 3 名"}],
            "next": 1,
        }
    )

    def exec_sql(args, selection):
        return AIScenarioResponse(
            scenario="global_copilot",
            agent_id="Agent 10",
            owner="core",
            route="nl2sql",
            answer_status="answered",
            summary="【演示数据】销量前3名",
            data_as_of="2026-12-09",
            model_used="mock:local-test",
            sql_result={
                "sql": "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3",
                "columns": ["SKU", "币种", "销量"],
                "rows": [["SKU-A100", "USD", "35"]],
            },
        )

    out = runner.run_planned(
        db=None,
        user=_user(),
        params={"question": q_two},
        plan=plan,
        payload={"question": q_two, "history": [], "observations": []},
        first_action=first,
        model="mock:local-test",
        ask_fn=lambda p, t: (orchestrator.Action(tool="finish"), "mock:local-test", ""),
        execute_fn=exec_sql,
        observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference,
        recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine,
        combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local,
        sku_codes_fn=sku_codes,
        verify_scope_fn=lambda: None,
        on_preview=lambda _: None,
    )
    assert out.response.answer_status == "partial"
    assert any("广告花费" in item for item in out.response.missing_items)
    assert out.stop.code == "partial_completed"

    # 2. Same metric, different grouping dimensions (by SKU vs by day).
    q_dims = "美国站近 7 天按 SKU 汇总销量；美国站近 7 天按日期汇总销量"
    dim_goals = extract_clause_goals(q_dims, branch="main")
    assert len(dim_goals) == 2
    p_dims = Plan(q_dims, {"question": q_dims}, orchestrator.READERS)
    p_dims.update([Task(id=1, tool="sql", quote="美国站近 7 天按 SKU 汇总销量")])
    assert any("日期" in item for item in p_dims.uncovered())

    # 3. Same metric & dimension, different Top N (top 3 vs top 10).
    q_limits = "美国站近 7 天按 SKU 汇总销量，取前 3 名；美国站近 7 天按 SKU 汇总销量，取前 10 名"
    limit_goals = extract_clause_goals(q_limits, branch="main")
    assert len(limit_goals) == 2 and {g.sql_limit for g in limit_goals} == {3, 10}
    p_lim = Plan(q_limits, {"question": q_limits}, orchestrator.READERS)
    p_lim.update([Task(id=1, tool="sql", quote="美国站近 7 天按 SKU 汇总销量，取前 3 名")])
    assert any("前10名" in item for item in p_lim.uncovered())

    # 4. Genuine duplicate SQL goals deduplicate into 1 goal.
    q_dup = "美国站近 7 天按 SKU 汇总销量，取前 3 名；美国站近 7 天按 SKU 汇总销量，取前 3 名"
    assert len(extract_clause_goals(q_dup, branch="main")) == 1


def test_r4_19_missing_sku_parent_clarifies_without_blocking_independent_todos():
    q = "补货测算，再查它的库存和我的待办"
    runner = HarnessRunner(budget=ExecutionBudget(seconds=20.0), allowed_readers=orchestrator.READERS)
    plan = Plan(q, {"question": q}, orchestrator.READERS)
    first = orchestrator.Action.model_validate(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "restock", "quote": "补货测算"},
                {"id": 2, "tool": "stock", "quote": "它的库存", "source": 1},
                {"id": 3, "tool": "todos", "quote": "我的待办"},
            ],
            "next": 1,
        }
    )
    scripted = [orchestrator.Action(tool="next", next=3), orchestrator.Action(tool="finish")]

    def exec_fn(args, selection):
        if selection[0] == "restock":
            return AIScenarioResponse(
                scenario="global_copilot",
                agent_id="Agent 10",
                owner="core",
                route="clarify",
                answer_status="clarify",
                summary="【演示数据】请指定补货商品的内部 SKU。",
                data_as_of="2026-12-09",
                model_used="local-router",
            )
        return _resp("【演示数据】待办清单", trace_node="tool:system.todos")

    out = runner.run_planned(
        db=None,
        user=_user(),
        params={"question": q},
        plan=plan,
        payload={"question": q, "history": [], "observations": []},
        first_action=first,
        model="mock:local-test",
        ask_fn=lambda p, t: (scripted.pop(0), "mock:local-test", ""),
        execute_fn=exec_fn,
        observe_fn=project_observations,
        sku_reference_fn=orchestrator._sku_reference,
        recoverable_reader_fn=orchestrator._recoverable_reader,
        combine_fn=orchestrator._combine,
        combined_summary_fn=orchestrator._combined_summary,
        local_fn=intent.local,
        sku_codes_fn=sku_codes,
        verify_scope_fn=lambda: None,
        on_preview=lambda _: None,
    )
    assert [step.status for step in out.response.copilot_plan] == ["clarify", "blocked", "answered"]
    assert out.response.answer_status == "partial"


def test_r4_20_to_23_nl2sql_prefix_and_offers_all_patterns():
    from app.ai.copilot import nl2sql, offers

    # #20-#21: SQL: shorthand is accepted as natural-language NL2SQL prefix, raw SQL stays rejected.
    assert nl2sql.PREFIX.match("SQL: 按仓库汇总可用库存")
    assert nl2sql.PREFIX.match("SQL：按仓库汇总可用库存")
    assert nl2sql.PREFIX.match("SQL问数：按仓库汇总可用库存")
    assert not nl2sql.PREFIX.match("SQL 教程是什么")
    with pytest.raises(ValueError, match="不接收 SQL"):
        nl2sql.domain("SELECT * FROM users", _user())

    # #22-#23: "全部都查" and "都查一下" both match offers.ALL identically.
    assert offers.ALL.fullmatch(offers.clean("全部都查"))
    assert offers.ALL.fullmatch(offers.clean("都查一下"))
    assert offers.select("全部都查", ["stock", "todos"], None) == (["stock", "todos"], None)
    assert offers.select("都查一下", ["stock", "todos"], None) == (["stock", "todos"], None)


# ---------------------------------------------------------------------------
# Round 5 pure deterministic unit tests (zero model mocks)
# ---------------------------------------------------------------------------


def test_r5_e01_to_e07_sql_semantic_validator_catches_order_group_limit_and_having():
    from app.ai.runtime.goals import (
        extract_clause_goals,
        extract_compiled_sql_spec,
        extract_sql_spec,
        validate_sql_against_goal,
    )

    q = "美国站近7天按 SKU 汇总销量，取前3名"
    spec = extract_sql_spec(q)
    assert spec["view"] == "sales"
    assert spec["metrics"] == frozenset({"quantity"})
    assert spec["dimensions"] == frozenset({"sku"})
    assert spec["sort"] == "desc"
    assert spec["limit"] == 3
    assert spec["order_expr"] == "sum_quantity"

    # Valid canonical SQL (with and without alias) passes.
    valid_sql = "SELECT sku, SUM(quantity) FROM sales GROUP BY sku ORDER BY SUM(quantity) DESC LIMIT 3"
    assert validate_sql_against_goal(q, valid_sql, view_name="sales") == (True, [])
    aliased_sql = "SELECT sku, SUM(quantity) AS total FROM sales GROUP BY sku ORDER BY total DESC LIMIT 3"
    assert validate_sql_against_goal(q, aliased_sql, view_name="sales") == (True, [])

    # E02: Missing ranking (no ORDER BY / LIMIT) MUST fail.
    ok, reasons = validate_sql_against_goal(q, "SELECT sku, SUM(quantity) FROM sales GROUP BY sku", view_name="sales")
    assert not ok and any("排序" in r for r in reasons) and any("前 3 名" in r for r in reasons)

    # E03/E07: Ranked by SKU instead of SUM(quantity) MUST fail.
    ok, reasons = validate_sql_against_goal(
        q, "SELECT sku, SUM(quantity) FROM sales GROUP BY sku ORDER BY sku DESC LIMIT 3", view_name="sales"
    )
    assert not ok and any("排序依据" in r for r in reasons)

    # E04: Missing SKU GROUP BY MUST fail.
    ok, reasons = validate_sql_against_goal(
        q, "SELECT SUM(quantity) FROM sales ORDER BY SUM(quantity) DESC LIMIT 3", view_name="sales"
    )
    assert not ok and any("分组维度" in r for r in reasons)

    # Wrong measure control MUST fail.
    ok, reasons = validate_sql_against_goal(
        q, "SELECT sku, SUM(revenue) FROM sales GROUP BY sku ORDER BY SUM(revenue) DESC LIMIT 3", view_name="sales"
    )
    assert not ok and any("指标" in r for r in reasons)

    # E06: Distinct HAVING thresholds must NEVER be deduplicated into one goal.
    q_having = "按SKU汇总可用库存，筛选可用库存低于10件的商品；按SKU汇总可用库存，筛选可用库存低于20件的商品"
    goals = extract_clause_goals(q_having, branch="main")
    assert len(goals) == 2
    assert goals[0].sql_having == frozenset({("sum_available", "<", "10")})
    assert goals[1].sql_having == frozenset({("sum_available", "<", "20")})
    # Compiled SQL AST extracts normalized HAVING decimals.
    compiled = extract_compiled_sql_spec("SELECT sku, SUM(available) FROM inventory GROUP BY sku HAVING SUM(available) < 10.0")
    assert compiled["having"] == frozenset({("sum_available", "<", "10")})
    ok_10, _ = validate_sql_against_goal(
        "按SKU汇总可用库存，筛选可用库存低于10件的商品",
        "SELECT sku, SUM(available) FROM inventory GROUP BY sku HAVING SUM(available) < 20",
        view_name="inventory",
    )
    assert not ok_10

    # Genuine duplicate SQL goals with identical HAVING still deduplicate to 1.
    q_dup = "按SKU汇总可用库存，筛选可用库存低于10件的商品；按SKU汇总可用库存，筛选可用库存低于10件的商品"
    assert len(extract_clause_goals(q_dup, branch="main")) == 1

    # Server-enforced mandatory partition columns (`currency`, `store`, `attribution_window`) stay accepted.
    ok_ads, _ = validate_sql_against_goal(
        "近7天按 SKU 统计花费超过10的广告",
        "SELECT sku, SUM(spend) FROM ads GROUP BY store, currency, attribution_window, sku HAVING SUM(spend) > 10",
        view_name="ads",
    )
    assert ok_ads


def test_r5_e08_to_e11_restock_short_quote_leading_basis_and_target_until():
    from app.ai.runtime.goals import clause_domains, extract_restock_target_days, isolate_task_clause

    # E10: Leading sales basis before comma MUST stay attached even when model quote is just "测算补货".
    assert isolate_task_clause("按近14天销量，测算补货", "测算补货", "restock") == "按近14天销量，测算补货"
    # #01 control: Independent sibling sales task MUST remain isolated from restock.
    assert isolate_task_clause("查近14天销量并测算补货", "测算补货", "restock") == "测算补货"
    assert isolate_task_clause("查近14天销量并测算补货", "查近14天销量", "sales") == "查近14天销量"

    # E11: "补到能卖14天" is parsed as 14d restock target and NEVER creates a phantom stock goal.
    assert extract_restock_target_days("测算补货，补到能卖14天") == [14]
    assert set(clause_domains("测算补货，补到能卖14天")) == {"restock"}
    assert set(clause_domains("按近14天销量，测算补货")) == {"restock"}

    # Full Plan.arguments() validation blocks unsupported basis/target BEFORE tool execution.
    for branch, expected_msg in (
        ("按近14天销量，测算补货", "固定按近 7 天销量"),
        ("测算补货，补到能卖14天", "仅支持目标覆盖 30 天"),
        ("测算补货，目标是两周", "仅支持目标覆盖 30 天"),
    ):
        q = f"查A100美西仓库存，如果覆盖不足7天就{branch}。"
        plan = Plan(q, {"question": q}, orchestrator.READERS)
        plan.update(
            [
                Task(id=1, tool="stock", quote="A100美西仓库存"),
                Task(id=2, tool="restock", quote="测算补货", gate=1),
            ]
        )
        plan.outputs[1] = _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
        plan.progress[1].status = "answered"
        plan.codes[1] = "SKU-A100"
        with pytest.raises(ValueError, match=expected_msg):
            plan.arguments(plan.tasks[2], orchestrator._sku_reference, None, _user())

    # E08 control: Legal 30d target passes binding cleanly.
    q_ok = "查A100美西仓库存，如果覆盖不足7天就测算补货，目标是30天。"
    plan_ok = Plan(q_ok, {"question": q_ok}, orchestrator.READERS)
    plan_ok.update(
        [
            Task(id=1, tool="stock", quote="A100美西仓库存"),
            Task(id=2, tool="restock", quote="测算补货", gate=1),
        ]
    )
    plan_ok.outputs[1] = _resp("【演示数据】库存", stock_levels=[_stock_row(3.4)])
    plan_ok.progress[1].status = "answered"
    plan_ok.codes[1] = "SKU-A100"
    bound = plan_ok.arguments(plan_ok.tasks[2], orchestrator._sku_reference, None, _user())
    assert bound["target_cover_days"] == 30 and bound["sku_code"] == "SKU-A100"
