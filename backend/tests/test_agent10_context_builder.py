"""Agent 10 planner and reference contracts. Use only in-memory snapshots."""
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.ai import chat_history, memory
from app.ai.copilot import long_term, offers
from app.ai.copilot.conditions import parse_rule
from app.ai.copilot.context_builder import (
    build_planner_payload, parse_stock_window, resolve_stock_context, resolve_stock_request, stock_read_goal,
)
from app.ai.schemas import AIScenarioResponse, StockMetric
from app.core.security import UserContext


US, UK = "store-amz-us", "store-amz-uk"
WEST, BRITAIN = "wh-fba-us", "wh-fba-uk"
FOLLOW = "它还够卖几天？"


def turn(question, *, stamp=1, **fields):
    result = AIScenarioResponse(**{
        "scenario": "global_copilot", "agent_id": "Agent 10", "owner": "core",
        "answer_status": "answered", "route": "erp_cross_domain", "trace_id": f"trace-{stamp}",
        "summary": "【演示数据】历史回复", "data_as_of": "2026-12-11", **fields,
    })
    return dict(question=question, result=result, stamp=stamp, ms=4, store_id=None, warehouse_id=None)


def item(code="SKU-A100", wh="FBA-US-ONT8", store=US, **fields):
    return {
        "module": "inventory", "tab": "balances", "ref_id": code, "store_id": store,
        "warehouse_code": wh, "title": "不要解析标题 SKU-A999", "detail": "旧库存 99 件", **fields,
    }


def stock(*rows, question="查 SKU-A100 在美西仓的库存", **fields):
    return turn(question, record_list={"heading": "分仓", "items": list(rows) or [item()]}, **fields)


def recall_entry(stamp, question, reply="回答"):
    return dict(trace=f"trace-{stamp}", stamp=stamp, question=question, reply=reply,
                date="2026-12-10", kind="chat", session="another")


def resolve(question=FOLLOW, *, turns=None, **params):
    return resolve_stock_context(question=question, params=params, turns=[stock()] if turns is None else turns)


def test_planner_window_and_fresh_containers_do_not_promote_user_claims_or_past_results():
    turns = [
        turn(str(i) + "甲" * 300, stamp=i, summary="上一轮有 998 件", model_audit={"calls": 8},
             graph_trace=[{"node": f"tool:read_{k}", "summary": "内部详情"} for k in range(6)])
        for i in range(7, 0, -1)
    ]
    original = deepcopy(turns)
    q = "假设库存有 500 件，按每天 10 件能卖多久？"
    payload = build_planner_payload(question=q, turns=turns)
    assert set(payload) == {"question", "history", "observations"}
    assert payload["question"] == q and payload["observations"] == []
    assert [row["question"][0] for row in payload["history"]] == list("234567")
    assert payload["history"][0] == {
        "question": "2" + "甲" * 239, "route": "erp_cross_domain", "reply": "",
        "tools": [f"tool:read_{k}" for k in range(5)],
    }
    payload["observations"].append({"fake": True})
    payload["history"][0]["tools"].clear()
    second = build_planner_payload(question=q, turns=turns)
    assert not second["observations"] and len(second["history"][0]["tools"]) == 5
    assert turns == original


def test_inventory_rule_is_a_user_predicate_and_sales_window_stays_in_its_branch():
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    rule = parse_rule(q)
    payload = build_planner_payload(question=q, turns=[stock()], rule=rule)
    assert payload["inventory_rule"] == {
        "scope": "查 SKU-A100 美西仓库存", "condition": "可售覆盖不足 7 天",
        "yes": "测算补货", "no": "查近 14 天销量",
    }
    assert payload["question"] == q and not payload["observations"]
    assert resolve(q)["status"] == "not_applicable"


def test_denials_redactions_and_private_turns_never_become_history():
    turns = [
        turn("被拒绝", answer_status="denied"), turn("不支持", answer_status="refused"),
        turn("脱敏前的问题", model_used="history-redacted"), turn("其他角色", success=False),
        turn("验证码是测试内容"), turn("查看手册", route="joint"),
    ]
    assert build_planner_payload(question="下一问", turns=turns)["history"] == []


def test_chat_history_respects_barrier_active_entries_names_and_control_events():
    recall = long_term.Recall([recall_entry(6, "聊聊故事")], barrier=2)
    turns = [
        turn("聊聊故事", stamp=6, route="conversation", summary="【演示数据】 【演示数据】" + "月" * 300),
        turn("已被更正的内容", stamp=5, route="conversation"),
        turn("你好", stamp=4, route="conversation", summary="我的密码不能出现"),
        turn("你好", stamp=3, route="conversation", model_used=chat_history.NAME_RECALL),
        turn("谢谢", stamp=2, route="conversation"),
        turn("我叫小林", stamp=0, route="conversation"),
    ]
    payload = build_planner_payload(question="继续讲故事", turns=turns, recall=recall)
    assert [(h["question"], h["reply"]) for h in payload["history"]] == [("你好", ""), ("聊聊故事", "月" * 260)]
    assert "memories" not in payload
    assert not build_planner_payload(question="库存", turns=turns)["history"]
    legacy = [turn(q, stamp=0, route="conversation") for q in ("我叫小林", "我叫什么", "忘记我的名字")]
    assert not build_planner_payload(question="继续", turns=legacy, recall=long_term.Recall([]))["history"]


def test_related_memories_are_bounded_and_never_contain_session_metadata():
    entries = [recall_entry(i, "月球" + "甲" * 300, "月球" + "乙" * 200) for i in range(7, 0, -1)]
    for row in entries:
        row["date"] = f"2026-12-0{row['stamp']}"
    recall = long_term.Recall(entries)
    payload = build_planner_payload(question="继续月球故事", turns=[turn("月球", stamp=7)], recall=recall)
    assert [row["date"] for row in payload["memories"]] == [f"2026-12-0{i}" for i in range(2, 7)]
    assert payload["memories"][0] == {
        "date": "2026-12-02", "user": "月球" + "甲" * 278, "assistant": "月球" + "乙" * 178,
    }
    payload["memories"][0].clear()
    assert entries[-2]["question"].startswith("月球")


@pytest.mark.parametrize("q,flags", [
    ("可以", {"acknowledgement": True}), ("第二个", {"social_index": True}), ("好", {}), ("第一个", {}),
])
def test_reading_again_cannot_take_an_offer_load_memory_or_replay_a_menu(monkeypatch, q, flags):
    def unexpected(*args, **kwargs):
        pytest.fail("the caller already supplied a scoped snapshot")

    recall = long_term.Recall([recall_entry(8, "另一会话的提议")])
    for owner, name in [(offers, "take"), (memory, "take_offer"), (memory, "get_session_history"),
                        (chat_history, "recent_context"), (long_term, "load"), (recall, "related")]:
        monkeypatch.setattr(owner, name, unexpected)
    previous = turn("你好", route="conversation", graph_trace=[{"node": "offer", "summary": "选项"}],
                    follow_up_questions=[offers.QUESTIONS["stock"]])
    turns = [previous, stock()]
    for _ in range(2):
        payload = build_planner_payload(question=q, turns=turns, recall=recall, **flags)
        assert "memories" not in payload and offers.QUESTIONS["stock"] not in str(payload)
        assert resolve(q, turns=turns)["status"] == "not_applicable"
        assert resolve("换英国呢", turns=turns)["status"] == "not_applicable"


@pytest.mark.parametrize("q", [FOLLOW, "这款还能卖多久？", "它在美西仓还有多少件？", "该商品的库存呢", "还能撑几天？"])
def test_only_current_identifiers_and_sources_survive_a_followup(q):
    turns = [turn("谢谢", route="conversation"), stock(summary="旧数量 123 件，标题 SKU-A999")]
    before = deepcopy(turns)
    params = {"role": "admin", "allowed_store_ids": ["*"], "session_id": "same", "sales_window_days": 30}
    answer = resolve_stock_context(question=q, turns=turns, params=params)
    assert answer == {
        "status": "resolved", "bindings": {"sku_code": "SKU-A100", "store_id": US, "warehouse_id": WEST},
        "sources": {"sku_code": "previous_turn", "store_id": "previous_turn",
                    "warehouse_id": "question" if "美西仓" in q else "previous_turn"},
        "missing": [],
    }
    assert turns == before and "sku_code" not in params


def test_three_turns_use_only_the_latest_link_and_drop_the_old_warehouse():
    first = stock(item(store=None))
    second = stock(question=FOLLOW)
    assert resolve(turns=[first])["bindings"] == {"sku_code": "SKU-A100", "warehouse_id": WEST}
    for q in ("换英国呢？", "那英国站呢", "换成 UK 呢", "换英 国呢"):
        assert resolve(q, turns=[second, first]) == {
            "status": "resolved", "bindings": {"sku_code": "SKU-A100", "store_id": UK},
            "sources": {"sku_code": "previous_turn", "store_id": "question"}, "missing": [],
        }
    page = resolve(store_id=UK)
    assert page["bindings"] == {"sku_code": "SKU-A100", "store_id": UK}
    assert page["sources"]["store_id"] == "page"
    assert resolve("换英国仓呢")["bindings"]["warehouse_id"] == BRITAIN
    assert resolve("换德国站呢")["missing"] == ["store_id"]


def test_explicit_sku_and_page_selection_take_priority_without_a_grant():
    changed = resolve("那 SKU-A200 呢？")
    assert changed["bindings"]["sku_code"] == "SKU-A200"
    assert changed["sources"]["sku_code"] == "question"
    page = resolve(sku_code="a200")
    assert page["bindings"] == {"sku_code": "SKU-A200"} and page["sources"] == {"sku_code": "page"}
    scoped = resolve("它在英国仓还能卖几天", turns=[], sku_code="SKU-A400")
    assert scoped["bindings"] == {"sku_code": "SKU-A400", "store_id": UK, "warehouse_id": BRITAIN}
    assert scoped["sources"] == {"sku_code": "page", "store_id": "question", "warehouse_id": "question"}


@pytest.mark.parametrize("q,params,key", [
    ("换英国呢", {"store_id": US}, "store_id"), ("换英国呢", {"warehouse_id": WEST}, "warehouse_id"),
    ("它在美西仓的库存呢", {"warehouse_id": BRITAIN}, "warehouse_id"),
    ("换 A200 呢", {"sku_code": "SKU-A100"}, "sku_code"),
    ("那 A100 和 A200 呢", {}, "sku_code"), (FOLLOW, {"sku_code": "*"}, "sku_code"),
    (FOLLOW, {"store_id": "*"}, "store_id"), (FOLLOW, {"warehouse_id": [WEST]}, "warehouse_id"),
    ("换 US UK 呢", {}, "store_id"),
    ("它在美西仓和深圳仓的库存呢", {}, "warehouse_id"),
])
def test_conflicts_never_return_a_partial_binding(q, params, key):
    answer = resolve(q, **params)
    assert answer["status"] == "ambiguous" and key in answer["missing"]
    assert answer["bindings"] == answer["sources"] == {}


def test_no_guess_from_multiple_subjects_warehouse_codes_or_task_sets():
    multiple = stock(item(), item("SKU-A200"))
    assert resolve(turns=[multiple])["missing"] == ["sku_code"]
    assert resolve(turns=[stock(item(), item(wh="SZ-CN"))])["missing"] == ["warehouse_id"]
    assert resolve(turns=[stock(item(wh=None))])["missing"] == ["warehouse_id"]
    assert resolve(turns=[stock(item(wh="OLD-ONT8"))])["missing"] == ["warehouse_id"]
    assert resolve(turns=[stock(item(), item(store=UK))])["missing"] == ["store_id"]
    multi = turn("先查库存，再查销量", route="multi_read", copilot_parts=[stock()["result"], turn("销量")["result"]])
    assert resolve("那英国呢", turns=[multi])["missing"] == ["task"]


def test_same_session_page_warehouse_and_single_catalog_link_are_valid_sources():
    previous = stock(item(wh=None), question="查这款的库存")
    previous["warehouse_id"] = WEST
    assert resolve(turns=[previous])["sources"]["warehouse_id"] == "previous_turn"
    catalog = turn("商品清单", record_list={"heading": "清单", "items": [
        item(module="catalog", tab="master", store=None, wh=None),
    ]})
    assert resolve("它的库存呢", turns=[catalog])["bindings"] == {"sku_code": "SKU-A100"}
    assert resolve("那英国呢", turns=[catalog])["status"] == "not_applicable"
    assert resolve("这款的库存呢", turns=[catalog], warehouse_id=WEST)["sources"]["warehouse_id"] == "page"


@pytest.mark.parametrize("latest", [
    turn("查 SKU-A200 美西仓库存", summary="仅有文字 SKU-A200"),
    turn("无权限", answer_status="denied"), turn("拒绝", answer_status="refused"),
    turn("", model_used="history-redacted"), turn("没有匹配商品", answer_status="clarify"),
    stock(answer_status="partial"), stock(item(todo_id="internal")),
    turn("晨报", record_list={"heading": "相关业务", "items": [item()], "supplement": True}),
    turn("查看手册", route="knowledge_rag"), turn("查订单", record_list={
        "heading": "订单", "items": [item(module="sales", tab="orders")],
    }),
])
def test_do_not_search_past_a_new_subject_or_privacy_boundary(latest):
    assert resolve(turns=[latest, stock()])["status"] == "ambiguous"
    assert resolve(turns=[])["missing"] == ["sku_code"]


@pytest.mark.parametrize("q", [
    "可以", "帮我看看", "查库存", "这些商品库存呢", "查 SKU-A100 在美西仓的库存",
    "它还够卖几天？如果不足 7 天就测算补货", "它的库存和销量呢", "按仓库统计它的库存",
    "这款库存覆盖怎么算", "它的利润呢", "第一名的库存", "先别查它的库存", "下单补库存",
    "SKU-A100 近 7 天卖了 37 件，美西仓可售 18 件。按这个速度还能卖几天？",
])
def test_unrelated_or_composite_requests_stay_on_their_original_path(q):
    assert resolve(q) == {"status": "not_applicable", "bindings": {}, "sources": {}, "missing": []}


def test_do_not_turn_a_sales_or_sql_continuation_into_a_stock_lookup():
    assert resolve("那英国站呢", turns=[turn("销售统计", route="nl2sql")])["status"] == "not_applicable"
    assert resolve("它还有多少件", turns=[turn("订单销量")])["status"] == "not_applicable"
    assert resolve(query_mode="nl2sql")["status"] == "not_applicable"


def test_recent_context_is_the_session_and_grant_boundary(monkeypatch):
    # Exercise the real session and scope comparisons using a stored row, without a database.
    actor = UserContext("employee", "user", "同事", "warehouse", (US,), (WEST,), allowed_modules=("inventory",))
    previous = stock()
    row = SimpleNamespace(
        input_json=json.dumps({"question": previous["question"], "session_id": "chat",
                               "_scope": chat_history.scope_key(actor), "_role": actor.role}),
        response_json=previous["result"].model_dump_json(), latency_ms=1,
    )
    monkeypatch.setattr(chat_history, "_input_field", lambda *_: "chat")
    monkeypatch.setattr(chat_history, "recent_rows", lambda *args, **kwargs: [row])
    assert resolve(turns=chat_history.recent_context(None, actor, "chat"))["status"] == "resolved"
    for user, sid in [(actor, "another"), (replace(actor, role="buyer"), "chat"),
                      (replace(actor, allowed_warehouse_ids=()), "chat"), (replace(actor, user_id="other"), "chat")]:
        turns = chat_history.recent_context(None, user, sid)
        assert not turns and resolve(turns=turns)["status"] == "ambiguous"
        assert request(FOLLOW, turns)["missing"] == ["sku_code"]
        assert request("换英国呢", turns)["status"] == "not_applicable"
        assert not build_planner_payload(question=FOLLOW, turns=turns)["history"]


def request(question, turns, **params):
    return resolve_stock_request(question=question, turns=turns, params=params)


def recorded(metric, *, sku="SKU-A300", wh="FBA-US-ONT8", window=14, question="那款呢"):
    previous = stock(item(sku, wh, stock={
        "product": "商品名", "warehouse": "仓名", "local": wh == "SZ-CN",
        "available": 500, "inbound": 40, "cover": 98.7, "age": 12, "eta": None,
        "risk": "normal", "outlook": "在途数量", "sales_through": "2026-12-10",
        "business_day": "2026-12-11", "window": window, "active_metric": metric,
    }), question=question, summary="假如可用库存有 500 件，预计还能卖 98.7 天。")
    previous["result"] = AIScenarioResponse.model_validate_json(previous["result"].model_dump_json())
    return previous


def test_metric_and_window_follow_the_verified_subject_across_stores_only():
    first = recorded("available", question="查一下A300美西仓库存。")
    second = request(FOLLOW, [first])
    assert second["active_metric"] is StockMetric.COVERAGE_DAYS
    assert second["metric_source"] == "question" and "active_metric" in second["invalidated"]
    previous = recorded(second["active_metric"], question=FOLLOW)
    before = deepcopy(previous)
    third = request("那英国呢？", [previous, first])
    assert third == {
        "status": "resolved", "bindings": {"sku_code": "SKU-A300", "store_id": UK},
        "sources": {"sku_code": "previous_turn", "store_id": "question"}, "missing": [],
        "active_metric": "coverage_days", "metric_source": "previous_turn",
        "sales_window_days": 14, "window_source": "previous_turn",
        "invalidated": ["store_id", "warehouse_id"],
    }
    assert previous == before and "500" not in str(third) and "98.7" not in str(third)
    previous["result"].summary = "另一个店铺的在途数量"
    previous["result"].record_list.items[0].detail = "平均库龄 1 天"
    assert request("那英国呢？", [previous]) == third
    assert set(resolve("那英国呢？", turns=[previous])) == {"status", "bindings", "sources", "missing"}


@pytest.mark.parametrize("question,metric", [
    ("它的可售天数呢", "coverage_days"), ("它还够卖几天", "coverage_days"),
    ("它的现货覆盖天数呢", "coverage_days"), ("它在途多少件", "inbound"),
    ("它的平均库龄呢", "average_age"), ("实际库存还有多少", "available"),
])
def test_explicit_current_goal_wins_and_incompatible_page_goal_clarifies(question, metric):
    previous = recorded("inbound" if metric != "inbound" else "available")
    current = request(question, [previous])
    assert (current["active_metric"], current["metric_source"]) == (metric, "question")
    locked = previous["result"].record_list.items[0].stock.active_metric
    assert request(question, [previous], active_metric=locked)["missing"] == ["active_metric"]
    if metric != "coverage_days":
        assert current["sales_window_days"] is None and current["window_source"] is None


def test_product_changes_keep_an_explicitly_requested_metric_but_drop_the_old_window():
    inbound = request("那A200呢", [stock(question="查A100美西仓在途数量")])
    assert inbound["active_metric"] == "inbound" and inbound["metric_source"] == "previous_turn"
    assert inbound["bindings"] == {"sku_code": "SKU-A200"}
    changed = request("那A200呢", [recorded("coverage_days", sku="SKU-A100", window=30)])
    assert changed["active_metric"] == "coverage_days" and changed["sales_window_days"] is None
    assert set(changed["invalidated"]) == {"sku_code", "store_id", "warehouse_id", "sales_window_days"}
    explicit = request("那A200呢", [recorded("coverage_days")], sales_window_days=7)
    assert (explicit["sales_window_days"], explicit["window_source"]) == (7, "page")


def test_age_survives_site_change_without_picking_a_warehouse_or_asserting_a_listing():
    previous = stock(item(wh="SZ-CN", store=None), item(store=None), question="查A100平均库龄")
    candidate = request("那英国站呢", [previous])
    assert candidate["active_metric"] == "average_age"
    assert candidate["bindings"] == {"sku_code": "SKU-A100", "store_id": UK}
    assert "warehouse_id" in candidate["invalidated"]
    assert request(FOLLOW, [previous])["missing"] == ["warehouse_id"]


def test_unrecorded_or_conflicting_goals_are_not_inferred_from_visible_values():
    previous = recorded(None, question="换美国呢")
    assert request("那A200呢", [previous, recorded("inbound")])["missing"] == ["active_metric"]
    assert request("那A200呢", [previous], active_metric="average_age")["metric_source"] == "page"
    assert request(FOLLOW, [stock(item(), item("SKU-A200"))])["missing"] == ["sku_code"]
    many = turn("查两件事", route="multi_read", copilot_parts=[stock()["result"], stock()["result"]])
    assert request("那英国呢", [many])["missing"] == ["task"]
    mixed = recorded("coverage_days")
    mixed["result"].record_list.items.extend(recorded("inbound")["result"].record_list.items)
    assert request("换英国呢", [mixed])["missing"] == ["active_metric"]


def test_unresolved_previous_sales_windows_need_a_new_selection():
    previous = recorded("coverage_days", window=14)
    previous["result"].record_list.items.extend(recorded("coverage_days", window=7)["result"].record_list.items)
    assert request("那英国呢", [previous])["missing"] == ["sales_window_days"]
    assert request("那英国呢", [previous], sales_window_days=30)["window_source"] == "page"
    assert request("它在途多少件", [previous])["active_metric"] == "inbound"
    assert request("那英国呢", [recorded("coverage_days", window=10)])["missing"] == ["sales_window_days"]
    legacy = recorded(None, window=7, question="它按近14天销量还够卖几天")
    assert request("那英国呢", [legacy])["missing"] == ["sales_window_days"]
    assert request("那英国呢", [legacy], sales_window_days=30)["sales_window_days"] == 30


def test_hypothesis_cannot_seed_or_revive_an_earlier_stock_binding():
    question = "假设A100库存500件"
    assert request(question, [recorded("inbound")])["status"] == "not_applicable"
    for assumed in [stock(question=question), turn(question, route="conversation"),
                    turn("库存500件", model_used="local-case-calculation"),
                    turn("试算", graph_trace=[{"node": "case_analysis", "summary": "500 件"}])]:
        latest = [assumed, recorded("inbound")]
        assert request("实际库存还有多少", latest)["missing"] == ["sku_code"]
        page = request("实际库存还有多少", latest, sku_code="SKU-A200")
        assert page["bindings"] == {"sku_code": "SKU-A200"} and page["active_metric"] == "available"


@pytest.mark.parametrize("question,days", [
    ("它按近 14 天销量还够卖几天", 14), ("按最近七天的日均销量，它还能卖多久？", 7),
    ("那近30天呢", 30), ("用过去14天销量它的可售天数呢", 14),
])
def test_explicit_coverage_window_replaces_history_and_never_overrides_locked_page(question, days):
    previous = recorded("coverage_days", window=30 if days != 30 else 14)
    current = request(question, [previous])
    assert (current["sales_window_days"], current["window_source"]) == (days, "question")
    assert "sales_window_days" in current["invalidated"]
    conflict = request(question, [previous], sales_window_days=14 if days != 14 else 7)
    assert conflict["missing"] == ["sales_window_days"] and not conflict["bindings"]
    assert request(FOLLOW, [previous], sales_window_days=10)["missing"] == ["sales_window_days"]
    assert request("查近14天销量", [previous])["status"] == "not_applicable"
    assert request("它按近7天按近14天还够卖几天", [previous])["missing"] == ["sales_window_days"]


@pytest.mark.parametrize("q", [
    "它按最近14天销量还够卖几天？", "它按最近14天销量算还够卖几天？",
    "它按最近14天销量预计还能卖几天？", "按过去两周的销售速度，这款还能撑多久？",
    "按过去２周的日均销量估算，这款还能撑几天？",
])
def test_coverage_basis_survives_spoken_modifiers(q):
    assert stock_read_goal(q) == (StockMetric.COVERAGE_DAYS, 14)
    candidate = request(q, [recorded("coverage_days", window=30)])
    assert candidate["active_metric"] == "coverage_days"
    assert (candidate["sales_window_days"], candidate["window_source"]) == (14, "question")
    assert request(q, [stock()], sales_window_days=7)["missing"] == ["sales_window_days"]
    with pytest.raises(ValueError):
        stock_read_goal(q, 7)


@pytest.mark.parametrize("period", ["21天", "三周", "几天", "半个月", "7到14天", "N天"])
def test_invalid_explicit_period_is_never_a_default(period):
    q = f"它按最近{period}销量预计还够卖几天？"
    assert parse_stock_window(q)["status"] == "ambiguous"
    assert request(q, [recorded("coverage_days")])["missing"] == ["sales_window_days"]
    with pytest.raises(ValueError):
        stock_read_goal(q)


def test_inventory_gate_keeps_its_own_window_without_reusing_threshold_or_sales_branch():
    q = "查A100美西仓按近14天销量计算的库存覆盖，如果不足7天就测算补货，否则查近30天销量。"
    rule = parse_rule(q)
    assert rule.text == "不足7天" and rule.no == "查近30天销量"
    for clause in (q, rule.scope):
        assert parse_stock_window(clause) == {
            "status": "resolved", "sales_window_days": 14, "window_source": "question",
        }
        assert stock_read_goal(clause) == (StockMetric.COVERAGE_DAYS, 14)
    assert request(q, [stock()])["status"] == "not_applicable"
    assert parse_stock_window("查库存覆盖，如果不足7天就查销量，否则查近30天销量")["status"] == "unspecified"
    assert parse_stock_window("查近30天销量，再查库存覆盖天数")["status"] == "unspecified"
    for other in ("查近14天销量", "测算14天的补货量", "按目标覆盖30天测算补货"):
        assert parse_stock_window(other)["status"] == "not_applicable"
        assert stock_read_goal(other) == (None, None)
        assert request(other, [stock()])["status"] == "not_applicable"


def test_independent_query_never_uses_an_unrelated_previous_subject():
    multi = turn("查A100美西仓库存，再查我的待办", route="multi_read",
                 copilot_parts=[stock()["result"], turn("待办")["result"]])
    several = stock(item(), item("SKU-A200"))
    q = "查SKU-A300美西仓按近14天销量还够卖几天？"
    fresh = request(q, [])
    assert fresh["bindings"] == {"sku_code": "SKU-A300", "warehouse_id": WEST}
    assert fresh["sales_window_days"] == 14
    for last in (multi, several, recorded("coverage_days", window=30), stock(answer_status="denied")):
        assert request(q, [last]) == fresh
        assert request(q, [last], sku_code="SKU-A200")["missing"] == ["sku_code"]
        assert request(q, [last], warehouse_id=BRITAIN)["missing"] == ["warehouse_id"]
        assert request(q, [last], sales_window_days=30)["missing"] == ["sales_window_days"]
    assert request("那英国呢", [multi])["missing"] == ["task"]
    assert request("它呢", [several])["missing"] == ["sku_code"]


def test_default_seven_is_not_a_user_choice_but_explicit_seven_survives_serialization():
    for metric in ("available", "inbound", "average_age", "coverage_days"):
        previous = recorded(metric, window=7)
        candidate = request(FOLLOW, [previous])
        assert (candidate["sales_window_days"], candidate["window_source"]) == (None, "default")
    for source in ("question", "page", "previous_turn", "default"):
        previous = recorded("coverage_days", window=7)
        previous["result"].record_list.items[0].stock.window_source = source
        previous["result"] = AIScenarioResponse.model_validate_json(previous["result"].model_dump_json())
        candidate = request("换英国呢", [previous])
        assert (candidate["sales_window_days"], candidate["window_source"]) == (
            (None, "default") if source == "default" else (7, "previous_turn")
        )
    assert request("换英国呢", [recorded("coverage_days", question="按最近7天销量还能卖多久", window=7)])[
        "window_source"
    ] == "previous_turn"
    assert parse_stock_window(FOLLOW, 30)["window_source"] == "page"


@pytest.mark.parametrize("join", ["并查", "再查", "然后查看", "同时查询"])
def test_multi_goal_handoff_preserves_inventory_window(join):
    q = f"查 A100 美西仓按近14天销量算还能卖几天，{join}我的待办"
    for turns in ([], [turn("无关历史")], [stock()]):
        assert request(q, turns, session_id="multi")["status"] == "not_applicable"
        assert parse_stock_window(q)["sales_window_days"] == 14
        assert build_planner_payload(question=q, turns=turns)["question"] == q


def test_comparison_handoff_does_not_turn_all_conjunctions_into_plans():
    q = "对比美国站 A100 和 A300 近7天的广告效率与库存覆盖天数"
    for turns in ([], [turn("无关历史")], [stock()]):
        assert request(q, turns, session_id="comparison")["status"] == "not_applicable"
        assert parse_stock_window(q)["status"] == "not_applicable"
    assert request("那 A100 和 A300 呢", [stock()])["missing"] == ["sku_code"]
    assert request("它按近14天销量算还能卖几天", [stock()], sales_window_days=7)["missing"] == ["sales_window_days"]


def test_direct_site_and_switch_preserve_the_same_listing_check_inputs():
    for turns in ([], [stock()], [stock(item(wh="SZ-CN"), question="查A100深圳仓库存")]):
        direct = request("查英国站 A100 库存", turns, session_id="direct")
        assert direct["status"] == "resolved"
        assert direct["bindings"] == {"sku_code": "SKU-A100", "store_id": UK}
        assert direct["sources"] == {"sku_code": "question", "store_id": "question"}
    switch = request("换英国呢", [stock()], session_id="switch")
    assert switch["bindings"] == direct["bindings"] and "warehouse_id" in switch["invalidated"]
    assert request("换英国呢", [], session_id="other")["status"] == "not_applicable"
    assert request("查英国站 A100 库存", [], store_id=US)["missing"] == ["store_id"]


@pytest.mark.parametrize("q", [
    "这些商品按近14天销量，哪些库存覆盖不足7天且在途大于0件？",
    "这些商品按近14天销量，哪些库存覆盖不足7天需要补货？",
    "这些商品按过去两周销量，哪些库存覆盖不足7天需要补货？",
])
def test_collection_sales_basis_ignores_filter_quantities_and_risk_wording(q):
    assert parse_stock_window(q) == {
        "status": "resolved", "sales_window_days": 14, "window_source": "question",
    }
    assert parse_stock_window(q, 7)["status"] == "ambiguous"
    assert parse_stock_window(q, 14)["sales_window_days"] == 14


@pytest.mark.parametrize("q", [
    "这些商品按近14天销量测算库存覆盖和补货量",
    "这些商品按目标覆盖30天测算补货",
    "查近14天销量",
])
def test_sales_inquiry_and_restock_calculation_do_not_become_inventory_basis(q):
    assert parse_stock_window(q)["status"] == "not_applicable"
    assert stock_read_goal(q) == (None, None)
