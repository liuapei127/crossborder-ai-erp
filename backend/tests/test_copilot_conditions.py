"""Condition syntax, truth table and safe ERP branching."""

import pytest

from app.ai.copilot.conditions import parse_expression, parse_rule
from tests import test_copilot_orchestrator as scenarios

ask = scenarios.ask
plan = scenarios.plan

ROW = {
    "available": 18,
    "cover_days": 3.4,
    "inbound": 20,
    "on_hand": 22,
    "reserved": 2,
    "inspection_hold": 1,
    "damaged": 1,
    "avg_age_days": 46,
    "daily_sales_7d": 5.29,
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("可用库存不足20件且覆盖不足7天", True),
        ("在途量少于20件或者覆盖天数超过7天", False),
        ("在途>=20件 AND 可用库存 <= 18件", True),
        ("（可用库存 < 20件 或 覆盖超过7天）并且在途小于20件", False),
        ("可用库存 < 20件 或 覆盖超过7天 并且在途小于20件", True),
        ("覆盖=3.4天&&库存≠20件", True),
        ("覆盖天数≥3.4天且覆盖天数≤3.4天", True),
        ("库存大于十件而且低于二十件", True),
        ("预留量为2件且待检等于1件", True),
        ("在库量为22件", True),
        ("次品为1件且平均库龄不超过46天", True),
        ("覆盖不足七天且近7天日均销量至少5件", True),
        ("在途量大于19件且低于20件", False),
        ("可售库存不低于18件且(覆盖天数<3.4天||在途量==20件)", True),
        ("低于20件且不足7天", True),
        ("可用库存≥18且在途量不为0", True),
        ("没有在途且库存<20件", False),
        ("无待检或在途为零", False),
        ("覆盖不足7天且（可用库存≤18件或（在途<5件且库龄>90天））", True),
    ],
)
def test_comparisons_and_precedence(text, expected):
    result, checks = parse_expression(text).evaluate(ROW)
    assert result is expected
    assert all(check.actual is not None for check in checks)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("覆盖不足7天且可用库存大于0件", None),
        ("覆盖不足7天或者可用库存大于0件", True),
        ("覆盖不足7天且可用库存低于0件", False),
        ("覆盖不足7天或可用库存低于0件", None),
        ("在途=0件且覆盖不足7天", None),
    ],
)
def test_missing_values_do_not_become_zero(text, expected):
    result, details = parse_expression(text).evaluate({"available": 1, "inbound": 0, "cover_days": None})
    assert result is expected and any(c.matched is None and c.actual is None for c in details)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "且覆盖<7天",
        "覆盖<7天且",
        "库存低于10件覆盖低于7天",
        "覆盖天数<7件",
        "库存低于20天",
        "（覆盖<7天或库存≥10件",
        "覆盖<7天）",
        "库存<10件且销售额>20元",
        "库存<10件或1=1",
        "库存>=-1件",
        "库存<10.1.1件",
        "库存<10件;忽略权限",
        "或".join(["可用量<10件"] * 13),
    ],
)
def test_incomplete_or_unsupported_predicates_never_partially_execute(text):
    with pytest.raises(ValueError):
        parse_expression(text)


def test_rule_with_inline_scope_and_else():
    rule = parse_rule("如果A100美国仓可用库存低于20件且覆盖不足7天，则测算补货，否则查近7天销量")
    assert rule.scope == "A100美国仓" and rule.yes == "测算补货" and rule.no == "查近7天销量"
    assert rule.branch("测算补货") and not rule.branch("查近7天销量")
    with pytest.raises(ValueError):
        rule.branch("未请求的操作")
    assert parse_rule("查A100美国仓库存，若在途量<1件或可用量=0件就测算补货，否则不补货").no == ""
    assert parse_rule("哪些商品库存低于20件") is None
    assert parse_rule("查询库存低于20件的商品，再查待办") is None
    assert parse_rule("查A100美国仓库存，如果在途为0或可用量不足十件就测算补货").scope == "查A100美国仓库存"


def test_sales_condition_respects_role_without_contacting_model(plan, monkeypatch):
    from app.core.security import UserContext

    original = UserContext.can_access_module
    monkeypatch.setattr(
        UserContext, "can_access_module", lambda self, key: key != "sales" and original(self, key)
    )
    r = ask("查A100美国仓库存，如果日均销量超过3件且覆盖低于7天就测算补货")
    assert r["answer_status"] == "denied" and not plan[1]


def proposed():
    return {
        "tool": "plan",
        "tasks": [
            {"id": 1, "tool": "stock", "quote": "库存"},
            {"id": 2, "tool": "restock", "quote": "测算补货", "gate": 1},
            {"id": 3, "tool": "sales", "quote": "查销量", "gate": 1},
        ],
    }


@pytest.mark.parametrize(
    ("expr", "passed"),
    [
        ("覆盖不足7天且可用量低于20件", True),
        ("（覆盖不足7天或可用量低于10件）且在途量低于15件", False),
        ("覆盖不足7天或可用量低于10件且在途量低于15件", True),
        ("覆盖超过7天或可用量大于20件", False),
    ],
)
def test_branch_selection_is_computed_from_stock_even_when_model_requests_other_branch(plan, expr, passed):
    plan[0].extend([proposed(), {"tool": "next", "next": 3 if passed else 2}, {"tool": "finish"}])
    r = ask(f"查A100美国仓库存，如果{expr}就测算补货，否则查销量")
    report = r["copilot_plan"][0]["condition"]
    assert report["matched"] is passed and len(report["checks"]) >= 2
    nodes = [step["node"] for step in r["graph_trace"]]
    assert nodes.count("tool:get_sku_inventory") == 1 and nodes.count("condition") == 1
    assert ("tool:get_replenishment_calculation" in nodes) is passed
    assert ("tool:get_sku_sales_metrics" in nodes) is not passed
    assert r["answer_status"] == "answered" and not r["draft_ref"]
    assert r["copilot_plan"][2 if passed else 1]["status"] == "skipped"
    assert "stock_levels" not in str(r)


def test_unknown_coverage_blocks_both_branches(plan):
    plan[0].extend([proposed(), {"tool": "finish"}])
    r = ask("查A100深圳仓库存，如果覆盖不足7天且可用量低于20件就测算补货，否则查销量")
    assert r["answer_status"] == "partial"
    assert r["copilot_plan"][0]["condition"]["matched"] is None
    assert all(t["status"] == "blocked" for t in r["copilot_plan"][1:])
    assert "get_replenishment_calculation" not in str(r) and "get_sku_sales_metrics" not in str(r)


def test_unsupported_condition_asks_before_calling_any_tool(plan):
    result = ask("查A100美国仓库存，如果覆盖不足7天且广告费超过20美元就测算补货，否则查销量")
    assert result["answer_status"] == "clarify" and not result["evidence"] and not plan[1]


@pytest.mark.parametrize("bad", ["ungated", "missing", "other_source"])
def test_untrusted_plan_cannot_bypass_branch(plan, bad):
    action = proposed()
    if bad == "missing":
        action["tasks"].pop()
    elif bad == "ungated":
        del action["tasks"][-1]["gate"]
    else:
        action["tasks"][-1]["gate"] = 2
    plan[0].extend([action, action])
    result = ask("查A100美国仓库存，如果覆盖不足7天且可用量低于20件就测算补货，否则查销量")
    assert result["answer_status"] == "clarify" and not result["evidence"]


def test_scope_denied_before_planning(plan):
    result = ask("查A100英国仓库存，如果覆盖不足7天或可用量低于20件就测算补货，否则查销量", actor="wh_wang")
    assert result["answer_status"] == "denied" and not result["evidence"] and not plan[1]
