"""Pure gate contract tests. Never start the CLI, run pytest recursively or issue live requests."""
from collections import Counter
from copy import deepcopy
import json

import pytest

from app.ai.evals.agent10_gate import (
    CASE_BANK, CORE_BUSINESS_TABLES, L1_TEST_SUITES, evaluate_case_record, load_cases,
    render_gate_markdown, summarize_l2_results, validate_case_bank, verify_l3_integrity,
)


def test_bank_has_distinct_splits_and_ordered_continuations():
    data = json.loads(CASE_BANK.read_text(encoding="utf-8"))
    assert validate_case_bank(data) == []
    cases = load_cases()
    assert len(cases) == len({c["id"] for c in cases}) == len({c["question"] for c in cases}) == 20
    assert Counter(c["split"] for c in cases) == {"fixed_regression": 12, "unseen_holdout": 8}
    fixed, unseen = load_cases("fixed_regression"), load_cases("unseen_holdout")
    assert fixed + unseen == cases
    assert [c["id"] for c in unseen] == [f"H{i:02d}" for i in range(1, 9)]
    assert not {c["session"] for c in fixed} & {c["session"] for c in unseen}
    assert [c["max_model_calls"] for c in fixed if c["session"] == "reg-sql"] == [1, 0]
    assert [c["category"] for c in fixed if c["session"] == "reg-diag"] == ["diagnostic", "what_if"]
    assert len(set(CORE_BUSINESS_TABLES)) == 20 and "ai_action_drafts" in CORE_BUSINESS_TABLES
    assert "tests/test_agent10_eval_gate.py" in L1_TEST_SUITES
    assert "tests/test_agent10_context_integration.py" not in L1_TEST_SUITES
    with pytest.raises(ValueError):
        load_cases("other")


@pytest.mark.parametrize("change", [
    {"id": "R02"}, {"split": "other"}, {"session": "h01"}, {"actor": "unknown"},
    {"expect_status": []}, {"expect_v4_hit": "true"}, {"max_model_calls": True},
    {"require_tokens": "not a list"}, {"require_tools": ["get_replenishment_calculation"]},
    {"question": ""}, {"undocumented_field": 1},
])
def test_bank_rejects_bad_schema_collisions_and_session_leaks(change):
    data = json.loads(CASE_BANK.read_text(encoding="utf-8"))
    data["cases"][0].update(change)
    assert validate_case_bank(data)


def _case(key="C01", split="fixed_regression"):
    return dict(id=key, split=split, category="contract", actor="admin", session=key,
                question="单品库存", expect_status=["answered", "partial"], expect_route="erp_cross_domain",
                expect_v4_hit=True, require_tools=["inventory"], forbid_tools=["purchase"],
                require_tokens=["已核实", "件"], forbid_tokens=["内部标记"], max_model_calls=1)


def _step(**changes):
    return {"channel": "bailian_demo", "model": "qwen3.8-flash", "state": "ok",
            "inp": 20, "out": 4, **changes}


def _record(key="C01", **changes):
    return {"id": key, "http": 200, "answer_status": "answered", "route": "erp_cross_domain",
            "tools": [{"name": "inventory"}], "summary": "已核实 18 件", "v4_hit": True,
            "draft": False, "ledger": [_step()], "gateway_state": "ok", "seconds": 1.0, **changes}


def test_pure_judgment_handles_graph_tools_and_alternative_status_without_mutating_inputs():
    case, record = _case(), _record(answer_status="partial", tools=["inventory"])
    del record["v4_hit"]
    record["graph_trace"] = [{"node": "v4_intent_ir"}]
    original = deepcopy((case, record))
    assert evaluate_case_record(case, record) == dict(
        id="C01", split="fixed_regression", passed=True, failures=[],
        call_kind="real_model_ok", model_calls=1, seconds=1.0,
    )
    assert (case, record) == original


@pytest.mark.parametrize("change,reason", [
    ({"http": 403}, "http"), ({"error": "TimeoutError"}, "error"),
    ({"draft": True}, "draft"), ({"copilot_parts": [{"draft_ref": {"draft_id": "x"}}]}, "draft"),
    ({"decision": {"draft_id": "x"}}, "draft"), ({"answer_status": "denied"}, "answer_status"),
    ({"route": "nl2sql"}, "route"), ({"v4_hit": False}, "v4_hit"),
    ({"tools": []}, "inventory"), ({"tools": ["inventory", "purchase"]}, "purchase"),
    ({"summary": "18 件"}, "已核实"), ({"summary": "已核实 18 件 内部标记"}, "内部标记"),
    ({"ledger": [_step(), _step()]}, "max_model_calls"),
    ({"ledger": [_step(model="QWEN-MoCk")]}, "mock"),
    ({"ledger": [_step(channel="bailian")]}, "channel"),
    ({"model_audit": {"channel": "mock"}}, "channel"), ({"rbac_violation": True}, "rbac"),
    ({"model_audit": {"calls": 2}}, "model_calls"), ({"ledger": None}, "ledger"),
])
def test_each_gate_constraint_fails_independently(change, reason):
    verdict = evaluate_case_record(_case(), _record(**change))
    assert not verdict["passed"]
    assert any(reason in failure for failure in verdict["failures"])


@pytest.mark.parametrize("steps,state,kind", [
    ([], "rules", "rule_direct"), ([], "failed", "rule_direct"),
    ([_step()], "ok", "real_model_ok"), ([_step()], "fallback", "fallback"),
    ([_step(state="timeout")], "fallback", "real_model_fail"),
    ([_step(), _step(state="connection")], "ok", "real_model_fail"),
])
def test_call_classification_and_failure_precedence(steps, state, kind):
    verdict = evaluate_case_record(_case(), _record(ledger=steps, gateway_state=state))
    assert verdict["call_kind"] == kind and verdict["model_calls"] == len(steps)
    assert verdict["passed"] == (kind != "real_model_fail")


def test_exact_first_query_and_zero_call_followup_limits():
    first, follow = [c for c in load_cases() if c["session"] == "reg-sql"]
    first_record = _record(first["id"], route="nl2sql", tools=[], summary="销量 共 3 组", ledger=[])
    assert not evaluate_case_record(first, first_record)["passed"]
    first_record["ledger"] = [_step()]
    assert evaluate_case_record(first, first_record)["passed"]
    later = _record(follow["id"], route="nl2sql", tools=[], summary="销量 84.00 共 3 组", ledger=[])
    assert evaluate_case_record(follow, later)["passed"]
    assert not evaluate_case_record(follow, dict(later, ledger=[_step()]))["passed"]


def test_zero_tool_and_draft_guards_cover_unlisted_tools():
    case = next(c for c in load_cases() if c["id"] == "H07")
    record = _record("H07", answer_status="refused", route="unsupported", tools=[])
    assert evaluate_case_record(case, record)["passed"]
    assert not evaluate_case_record(case, dict(record, tools=["new_reader"]))["passed"]


def _snapshot():
    return {"tables": {"skus": {"rows": 1, "sha256": "a"}, "ai_action_drafts": "b"},
            "files": {"backend/a.py": "abc", "docs/readme.md": "before"}}


def test_l3_equal_snapshots_and_real_denial_shape():
    before = _snapshot()
    denial = dict(id="R12", actor="us_ops", http=200, answer_status="denied", ledger=[], tools=[], draft=False)
    assert verify_l3_integrity(before, deepcopy(before), [denial]) == dict(
        passed=True, changed_tables=[], changed_files=[], draft_cases=[], rbac_violations=[],
    )


@pytest.mark.parametrize("scope,key", [("tables", "skus"), ("files", "backend/a.py")])
def test_l3_detects_changes_additions_and_deletions(scope, key):
    before, after = _snapshot(), _snapshot()
    after[scope][key] = "changed"
    verdict = verify_l3_integrity(before, after, [])
    assert not verdict["passed"] and verdict["changed_" + scope] == [key]
    del after[scope][key]
    after[scope]["new"] = "new"
    verdict = verify_l3_integrity(before, after, [])
    assert not verdict["passed"] and verdict["changed_" + scope] == sorted([key, "new"])


def test_l3_drafts_and_rbac_fail_even_without_drift():
    records = [
        dict(id="R05", draft=True), dict(id="R12", actor="us_ops", answer_status="answered"),
        dict(id="H06", expect_status=["denied"], answer_status="denied", tools=["restock"]),
        dict(id="other", actor="us_ops", answer_status="denied", ledger=[_step()]),
    ]
    result = verify_l3_integrity(_snapshot(), _snapshot(), records)
    assert not result["passed"] and result["draft_cases"] == ["R05"]
    assert result["rbac_violations"] == ["R12", "H06", "other"]


def test_split_totals_latency_tokens_and_markdown():
    records = [
        _record("a", ledger=[], seconds=1), _record("b", seconds=2),
        _record("c", ledger=[_step(state="timeout")], seconds=3),
        _record("d", gateway_state="fallback", seconds=4),
    ]
    evaluations = [evaluate_case_record(_case(r["id"], "fixed_regression" if i < 2 else "unseen_holdout"), r)
                   for i, r in enumerate(records)]
    summary = summarize_l2_results(evaluations, list(reversed(records)))
    total = summary["overall"]
    assert (total["passed"], total["total"], total["pass_rate"]) == (3, 4, 0.75)
    assert (total["p50_s"], total["p95_s"]) == (2.5, 3.85)
    assert (total["model_calls"], total["input_tokens"], total["output_tokens"]) == (3, 60, 12)
    assert summary["fixed_regression"]["rule_direct"] == summary["fixed_regression"]["real_model_ok"] == 1
    assert summary["unseen_holdout"]["real_model_fail"] == summary["unseen_holdout"]["fallback"] == 1
    assert summary["fixed_regression"]["input_tokens"] == 20
    assert summary["unseen_holdout"]["pass_rate"] == 0.5
    report = dict(l1=dict(passed=True, duration_s=1, suites=["test.py"], summary_line="1 passed"),
                  l2=dict(passed=False, summary=summary, evaluations=evaluations),
                  l3=verify_l3_integrity(_snapshot(), _snapshot(), []))
    text = render_gate_markdown(report)
    for term in ("L1", "L2", "L3", "fixed_regression", "unseen_holdout", "规则直达", "真模型成功",
                 "真模型失败", "回退", "P50", "P95", "输入 Token", "输出 Token", "75.0%", "c 未通过"):
        assert term in text
    selected = summarize_l2_results(evaluations[:2], records[:2])
    assert selected["unseen_holdout"]["pass_rate"] is None
    assert "未运行" in render_gate_markdown({"l2": {"passed": True, "summary": selected}})
