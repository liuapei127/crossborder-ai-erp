"""Planner observations are display strings, never condition inputs."""
from copy import deepcopy
from decimal import Decimal

import pytest

from app.ai.copilot.conditions import parse_rule
from app.ai.copilot.context_builder import resolve_stock_request
from app.ai.copilot.observations import project_observations, stock_level
from app.ai.schemas import AIScenarioResponse, StockMetric


def result(**fields):
    return AIScenarioResponse(**{
        "scenario": "global_copilot", "agent_id": "Agent 10", "owner": "core",
        "route": "erp_cross_domain", "answer_status": "answered", "data_as_of": "2026-12-11",
        "summary": "【演示数据】标题改写，旧值 999 件", **fields,
    })


def level(code="SKU-A100", wh="FBA-US-ONT8", **values):
    return {
        "sku_code": code, "warehouse_code": wh, "available": 18, "inbound": 0, "cover_days": 3.4,
        "warehouse_id": "private-warehouse", "sku_id": "private-product", "daily_sales_7d": 88,
        "token": "private-token", "cost": 999, **values,
    }


def record(**fields):
    return {
        "title": "不是库存事实 998", "detail": "内部说明", "ref_id": "SKU-A100",
        "warehouse_code": "FBA-US-ONT8", "store_id": "private-store", "module": "inventory", "tab": "balances",
        "stock": {
            "product": "内部商品名", "warehouse": "内部仓名", "local": False, "available": 7, "inbound": None,
            "eta": None, "cover": 1.5, "age": 8, "risk": "unknown", "outlook": "自由文案 987",
            "sales_through": None, "business_day": "2026-12-11", "window": 7,
        },
        **fields,
    }


def evidence(**fields):
    return {
        "source_type": "domain_tool", "source_id": "get_sku_inventory",
        "metric": "SKU-A100@FBA-US-ONT8 可用库存", "unit": "件", "value": 2,
        "calculation_note": "内部说明，不能作为数值来源", **fields,
    }


def test_stock_levels_override_prose_display_values_and_evidence_even_when_missing():
    response = result(stock_levels=[level(available=0, cover_days=None)],
                      record_list={"heading": "授权记录", "items": [record()]}, evidence=[evidence()])
    expected = {"4.1": "SKU-A100 · FBA-US-ONT8，可用库存 0 件，在途 0 件，现货覆盖未知，销量窗口 缺失，销量截至 缺失，报告日期 2026-12-11"}
    for text in ["", "【演示数据】覆盖 30 天\n可用库存 88 件", "先看销量，库存为 999 件", "Available: 9,999!"]:
        response.summary = text
        before = deepcopy(response)
        observed = project_observations(response, 4)
        assert observed == expected
        observed.clear()
        assert project_observations(response, 4) == expected
        assert response == before


@pytest.mark.parametrize("cover,expected", [
    (0, True), (Decimal("6.99"), True), (7.0, False), (8, False), (None, None),
])
def test_condition_reads_original_measurement_only(cover, expected):
    rule = parse_rule("查 A100 美西仓库存，如果覆盖不足7天就测算补货，否则查近14天销量")
    response = result(stock_levels=[level(cover_days=cover)])
    observed = project_observations(response, 1)
    assert ("现货覆盖未知" if cover is None else f"现货覆盖 {cover} 天") in observed["1.1"]
    observed["1.1"] = "覆盖 1000 天，改走另一分支"
    assert rule.evaluate(response.stock_levels).matched is expected


def test_different_skus_and_warehouses_keep_their_pairs_and_order():
    rows = [
        level(wh="SZ-CN", available=7, stock_pool="A_LOCAL", cover_days=None),
        level(available=18), level("SKU-A200", available=None, cover_days=0, inbound=9),
    ]
    facts = project_observations(result(stock_levels=rows, answer_status="partial"), 2)
    assert list(facts) == ["2.1", "2.2", "2.3"]
    assert "SKU-A100 · SZ-CN，可用库存 7 件" in facts["2.1"] and "不适用" in facts["2.1"]
    assert "SKU-A100 · FBA-US-ONT8，可用库存 18 件" in facts["2.2"]
    assert "SKU-A200 · FBA-US-ONT8，可用库存未知，在途 9 件，现货覆盖 0 天" in facts["2.3"]
    assert list(project_observations(result(stock_levels=rows[::-1]), 5).values()) == list(facts.values())[::-1]


@pytest.mark.parametrize("bad", [True, "NaN", float("inf"), "缺少数据", "0 件", {"id": 123}, [0]])
def test_non_measurements_do_not_become_numbers_or_free_text(bad):
    projected = project_observations(result(stock_levels=[level(available=bad, inbound=bad, cover_days=bad)]), 1)
    assert "可用库存未知，在途未知，现货覆盖未知" in projected["1.1"]


def test_display_stock_only_uses_trusted_business_codes_and_measurements():
    response = result(record_list={"heading": "库存", "items": [
        record(), record(module="sales", tab="orders"), record(ref_id="ui-private-id"),
        record(warehouse_code=None), record(todo_id="private-todo"),
    ]})
    assert project_observations(response, 3) == {
        "3.1": "SKU-A100 · FBA-US-ONT8，可用库存 7 件，在途未知，现货覆盖 1.5 天，平均库龄 8.0 天，销量窗口 7 天，销量截至 未知"
    }
    response.record_list.items[0].stock.local = True
    assert "现货覆盖不适用" in project_observations(response, 3)["3.1"]


def test_evidence_requires_exact_tool_metric_subject_unit_and_numeric_value():
    response = result(evidence=[
        evidence(), evidence(metric="SKU-A200@FBA-UK-BHX4 在途数量", value=0),
        evidence(unit="元"), evidence(source_type="formula"), evidence(source_id="other"),
        evidence(value="模型猜测 10 件"), evidence(metric="可用库存"), evidence(value=None),
        evidence(metric="SKU-A100@FBA-US-ONT8 到仓覆盖", value="明天到仓"),
    ])
    assert project_observations(response, 1) == {
        "1.1": "SKU-A100 · FBA-US-ONT8，可用库存 2 件",
        "1.2": "SKU-A200 · FBA-UK-BHX4，在途数量 0 件",
    }


@pytest.mark.parametrize("fields", [
    {"route": "stock"}, {"graph_trace": [{"node": "tool:get_sku_inventory", "summary": "未取得数据"}]},
    {"stock_levels": [level(wh=None)]}, {"stock_levels": [level(code="SKU-A100\n内部内容")]},
    {"record_list": {"heading": "授权记录", "items": [record(stock=None)]}},
    {"evidence": [evidence(metric="自由文本")]},
    {"evidence": [evidence(source_id="case_math", source_type="formula")]},
    {"graph_trace": [{"node": "case_analysis", "summary": "只用题设"}]},
])
def test_no_summary_fallback_for_unprojectable_stock_or_assumptions(fields):
    assert project_observations(result(**fields), 1) == {}


@pytest.mark.parametrize("fields", [
    {"success": False}, {"answer_status": "denied"}, {"answer_status": "refused"},
    {"answer_status": "clarify"}, {"route": "permission_denied"}, {"route": "conversation"},
    {"route": "execution_history"}, {"route": "joint"}, {"route": "knowledge_rag"},
    {"model_used": "history-redacted"}, {"evidence": [evidence(source_type="rag_document")]},
    {"copilot_parts": [result(route="knowledge_rag")]},
])
def test_protected_answers_never_expose_even_otherwise_displayable_fields(fields):
    assert project_observations(result(stock_levels=[level()], **fields), 6) == {}


def test_sql_preview_keeps_only_first_five_display_rows_and_safe_summary_lines():
    response = result(
        route="nl2sql", summary="【演示数据】首组数据\nSELECT * FROM private_table\n共 6 组",
        sql_result={
            "sql": "SELECT private_id FROM private_table", "columns": ["SKU", "销量"],
            "rows": [[f"SKU-A{i}00", str(i)] for i in range(1, 7)],
            "details": [{"heading": "敏感细节", "items": [record(ref_id="private-link")]}],
        },
        model_audit={"user_id": "私有账号"}, trace_id="内部追踪",
    )
    assert project_observations(response, 5) == {
        "5.1": "首组数据", "5.2": "共 6 组",
        **{f"5.{i+2}": f"SKU SKU-A{i}00，销量 {i}" for i in range(1, 6)},
    }
    response.sql_result.columns = ["ref_id", "销量"]
    assert project_observations(response, 5) == {"5.1": "首组数据", "5.2": "共 6 组"}


def test_non_stock_limits_clean_numbering_and_no_control_metadata():
    lines = ["", "密码不可用", "ref_id=private", "某人@example.com", "手机号 13800000000",
             "待办 private", "操作 target-key", "追踪 trace-key",
             "过" * 221, "界" * 220, *(f"  第 {i} 行  " for i in range(15))]
    response = result(summary="【演示数据】" + "\n".join(lines), trace_id="trace-key",
                      record_list={"heading": "内部", "items": [
                          record(module="system", tab="todos", todo_id="private", ref_id="target-key", stock=None),
                      ]})
    expected = {"1.1": "界" * 220, **{f"1.{i+2}": f"第 {i} 行" for i in range(11)}}
    assert project_observations(response, 1) == expected
    assert len(project_observations(result(stock_levels=[level()] * 20), 1)) == 12


def test_combined_preview_never_reuses_the_outer_answer_or_reorders_parts():
    response = result(route="multi_read", copilot_parts=[result(summary="个人待办"), result(stock_levels=[level()])])
    observed = project_observations(response, 3)
    assert observed["3.1"] == "个人待办" and "可用库存 18 件" in observed["3.2"]
    assert "999" not in str(observed)


@pytest.fixture
def read_inventory(fresh_demo_db, monkeypatch):
    """Exercise the real reader, graph and response assembly, without a planner."""
    from app.ai.agents.inventory import tools as inventory_tools
    from app.ai.graphs import copilot_graph
    from app.core.config import settings
    from app.core.database import SessionLocal
    from app.core.security import scheduled_user

    monkeypatch.setattr(settings, "copilot_demo_router", True)
    monkeypatch.setattr(settings, "model_channel", "off")
    calls = []
    original = inventory_tools.tool_registry.invoke

    def invoke(name, **kwargs):
        if name == "get_sku_inventory":
            calls.append({key: value for key, value in kwargs.items() if key not in ("db", "user")})
        return original(name, **kwargs)

    monkeypatch.setattr(inventory_tools.tool_registry, "invoke", invoke)
    with SessionLocal() as db:
        user = scheduled_user("u-admin", db)

        def read(question, tool="stock", **params):
            return copilot_graph._execute(db, user, {"question": question, **params}, (tool, None))

        yield read, calls


def history_row(question, response):
    encoded = response.model_dump_json()
    assert "stock_levels" not in encoded and "stock_pool" not in encoded
    restored = AIScenarioResponse.model_validate_json(encoded)
    assert not restored.stock_levels
    return {"question": question, "result": restored}


def read_candidate(read, candidate):
    # The caller already checked authorization. A neutral label here makes
    # the test fail if the graph discards the structured goal and reparses it.
    assert candidate["status"] == "resolved"
    return read(candidate["bindings"]["sku_code"] + " 分仓库存", **candidate["bindings"],
                _stock_metric=candidate["active_metric"], sales_window_days=candidate["sales_window_days"])


def test_domestic_pool_preserved_from_balance_reader_through_graph_to_condition(read_inventory):
    read, calls = read_inventory
    q = "查A100深圳中转仓库存"
    first = read(q)
    assert first.stock_levels[0]["stock_pool"] == "A_LOCAL"
    prior = history_row(q, first)
    candidate = resolve_stock_request(question="它还够卖几天", params={}, turns=[prior])
    assert candidate["active_metric"] == "coverage_days"
    response = read_candidate(read, candidate)
    assert len(calls) == 2 and calls[-1]["warehouse_id"] == "wh-sz-cn"
    assert response.record_list.heading.startswith("国内中转，现货覆盖不适用")
    assert "现货覆盖不适用" in project_observations(response, 2)["2.1"]
    assert "现货覆盖未知" not in str(project_observations(response, 2))
    assert response.stock_levels[0]["cover_days"] is None
    rule = parse_rule("查A100深圳仓库存，如果覆盖不足7天就测算补货")
    assert rule.evaluate(response.stock_levels).matched is None
    assert "stock_levels" not in response.model_dump()
    assert "stock_levels" not in result(copilot_parts=[response]).model_dump_json()
    history_row("它还够卖几天", response)


@pytest.mark.parametrize("follow,window", [("它还够卖几天", 7), ("它按近14天销量还够卖几天", 14)])
def test_three_reads_switch_to_new_fba_balance_and_keep_coverage_first(read_inventory, monkeypatch, follow, window):
    from app.domains.inventory import operations as inventory
    from app.models.entities import InventoryBalance, SKU, Warehouse

    read, calls = read_inventory
    first_q = "查A300美西仓库存"
    first = read(first_q)
    assert first.record_list.items[0].stock.active_metric == "available"
    second = read_candidate(read, resolve_stock_request(
        question=follow, params={}, turns=[history_row(first_q, first)],
    ))
    assert second.record_list.items[0].stock.active_metric == "coverage_days"
    second.summary = "改写后的回答只提在途"
    third = resolve_stock_request(question="换英国呢", params={}, turns=[history_row(follow, second)])
    assert third["active_metric"] is StockMetric.COVERAGE_DAYS
    assert third["sales_window_days"] == (None if window == 7 else window)
    assert third["window_source"] == ("default" if window == 7 else "previous_turn")
    assert "warehouse_id" not in third["bindings"]

    # Seed has a UK listing but no UK A300 balance. Supply a distinct UK
    # business row below the real inventory reader without writing a balance.
    def uk_balances(db, user, sku_code, warehouse_id, *, today, window, store_id):
        assert sku_code == "SKU-A300" and store_id == "store-amz-uk" and warehouse_id is None
        balance = InventoryBalance(id="private", on_hand=28, reserved=4, damaged=0, inspection_hold=0,
                                   inbound=1, avg_age_days=8)
        row = inventory.balance_row(balance, db.get(SKU, "sku-a300"), db.get(Warehouse, "wh-fba-uk"), 2)
        row.update(sales_window_days=window, sales_through="2026-12-10", demand_qty=2 * window,
                   demand_issues=[], recent_daily_sales=2)
        return inventory.DEMO_DATE, [row]

    monkeypatch.setattr(inventory, "balances", uk_balances)
    answer = read_candidate(read, third)
    assert len(calls) == 3 and calls[-1].get("sales_window_days", 7) == window
    assert answer.record_list.heading.startswith("FBA 现货预计还能卖 12.0 天")
    assert answer.record_list.items[0].stock.window == window
    assert answer.stock_levels[0]["stock_pool"] == "B_FBA"
    assert answer.stock_levels[0]["cover_days"] == 12.0
    assert "FBA-UK-BHX4" in project_observations(answer, 3)["3.1"]
    assert "FBA-US-ONT8" not in answer.model_dump_json()
    assert "stock_levels" not in answer.model_dump_json()


def test_empty_uk_inventory_cannot_fall_back_to_us_quantity(read_inventory):
    read, _ = read_inventory
    answer = read("SKU-A300 分仓库存", sku_code="SKU-A300", store_id="store-amz-uk",
                  _stock_metric=StockMetric.COVERAGE_DAYS)
    assert answer.answer_status == "partial" and not answer.stock_levels
    assert project_observations(answer, 1) == {}
    assert "未查到" in answer.summary and "FBA-US-ONT8" not in answer.summary


def test_fba_missing_demand_stays_unknown_and_explicit_window_reaches_reader(read_inventory, monkeypatch):
    from app.domains.inventory import operations as inventory

    read, calls = read_inventory
    monkeypatch.setattr(inventory, "daily_sales", lambda *args, **kwargs: (inventory.DEMO_DATE, {}))
    response = read("查A200美西仓按近14天销量还能卖几天")
    assert calls[0]["sales_window_days"] == 14 and response.stock_levels[0]["stock_pool"] == "B_FBA"
    assert response.stock_levels[0]["cover_days"] is None
    assert "现货覆盖未知" in project_observations(response, 1)["1.1"]
    assert response.record_list.heading.startswith("缺少有效销量")
    assert response.record_list.items[0].stock.window == 14
    mismatch = read("查A200美西仓按近14天销量还能卖几天", sales_window_days=7)
    assert mismatch.answer_status == "clarify" and len(calls) == 1


def test_product_switch_requeries_inbound_and_untrusted_extra_cannot_set_metric(read_inventory):
    read, _ = read_inventory
    q = "查A100美西仓在途数量"
    first = read(q, sku_code="SKU-A100", _stock_metric="average_age")
    assert first.record_list.heading.startswith("在途 20 件")
    second = resolve_stock_request(question="那A200呢", params={}, turns=[history_row(q, first)])
    assert second["active_metric"] == "inbound"
    answer = read_candidate(read, second)
    assert answer.record_list.heading.startswith("在途 0 件")
    assert answer.stock_levels[0]["sku_code"] == "SKU-A200"
    assert "在途 0 件" in project_observations(answer, 1)["1.1"]


def test_average_age_keeps_per_warehouse_focus_and_does_not_reload_old_scope(read_inventory, monkeypatch):
    from app.ai.graphs import copilot_graph

    read, calls = read_inventory
    first = read("查A100平均库龄")
    assert first.record_list.heading.startswith("平均库龄按仓分别列示")
    assert all(item.stock.active_metric == "average_age" for item in first.record_list.items)
    prior = history_row("查A100平均库龄", first)
    switch = resolve_stock_request(question="那英国站呢", params={}, turns=[prior])
    # A's Listing validation will reject A100 in the UK. Only inspect the candidate.
    assert switch["active_metric"] == "average_age" and "warehouse_id" not in switch["bindings"]
    monkeypatch.setattr(copilot_graph, "get_session_history", lambda *_: pytest.fail("duplicate history load"))
    monkeypatch.setattr(copilot_graph, "append_session_turn", lambda *args, **kwargs: None)
    second = read("SKU-A100 分仓库存", session_id="same", sku_code="SKU-A100",
                  warehouse_id="wh-fba-us", _stock_metric=StockMetric.AVERAGE_AGE)
    assert len(calls) == 2 and second.record_list.heading.startswith("平均库龄 18 天")


def test_inspection_projects_only_returned_rows_and_refilters_on_followup(read_inventory):
    read, calls = read_inventory
    first = read("查询各仓待检库存", "inspection", session_id="inspection")
    assert first.record_list and all(item.stock is None for item in first.record_list.items)
    facts = project_observations(first, 1)
    local = next(line for line in facts.values() if "SKU-A100 · SZ-CN" in line)
    assert "待检 2 件，次品 1 件，预留 0 件" in local and "可用库存 7 件，在途 0 件" in local
    assert first.data_as_of in local and "来源" in local
    assert all("warehouse_id" not in line and "inv-a100" not in line for line in facts.values())
    first.summary = "无库存"
    first.evidence.clear()
    for item in first.record_list.items:
        item.detail = "待检 999 件"
    assert project_observations(first, 1) == facts
    history_row("查询各仓待检库存", first)
    follow = read("哪些还有次品和预留", "inspection", session_id="inspection")
    assert len(calls) == 1 + len({item.warehouse_code for item in first.record_list.items})
    assert {(row["sku_code"], row["warehouse_code"]) for row in follow.stock_levels} == {
        (item.ref_id, item.warehouse_code) for item in follow.record_list.items
    }
    assert all(row["damaged"] > 0 and row["reserved"] > 0 for row in follow.stock_levels)
    lines = project_observations(follow, 2)
    assert any("SKU-A200" in line and "次品 2 件，预留 6 件" in line for line in lines.values())
    assert all("SKU-A100" not in line and len(line) <= 220 for line in lines.values())
    history_row("哪些还有次品和预留", follow)


def test_inspection_missing_is_not_zero_and_previous_scope_stays_locked(read_inventory, monkeypatch):
    from app.domains.inventory import operations as inventory

    read, calls = read_inventory
    original = inventory.balances

    def missing(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        for row in rows:
            row["damaged"] = None
        return day, rows

    monkeypatch.setattr(inventory, "balances", missing)
    first = read("查A200美西仓待检库存", "inspection", session_id="limited")
    assert "次品未知" in project_observations(first, 1)["1.1"]
    second = read("哪些还有次品和预留", "inspection", session_id="limited")
    assert calls[-1]["sku_code"] == "SKU-A200" and calls[-1]["warehouse_id"] == "wh-fba-us"
    assert second.answer_status == "partial" and not second.stock_levels
    zero = read("哪些商品次品库存为零", "inspection", sku_code="SKU-A200", warehouse_id="wh-fba-us")
    assert zero.answer_status == "partial" and not zero.stock_levels
    assert project_observations(zero, 1) == {}


@pytest.mark.parametrize("q", [
    "哪些还有次品和预留？", "哪些商品还有次品和预留？", "其中哪些还有次品和预留？",
    "其中哪些还有次品和预留呢？", "其中哪些同时有次品和预留？", "哪些商品还有次品和预留库存呢？",
    "哪些商品还有次品和预留库存呢，麻烦列一下。", "刚才这些商品里哪些有次品？",
])
def test_filtered_inspection_continuation_never_recovers_excluded_a200(read_inventory, q):
    from app.ai.copilot import stock_followup

    read, calls = read_inventory
    first = read("只看有待检库存的商品。", "inspection", session_id="held")
    assert {(r.ref_id, r.warehouse_code) for r in first.record_list.items} == {("SKU-A100", "SZ-CN")}
    if stock_followup.requested(q):
        prior = history_row("只看有待检库存的商品。", first)
        assert stock_followup.answer(None, None, {}, q, [prior]) is None
    follow = read(q, "inspection", session_id="held")
    assert calls[-1]["warehouse_id"] == "wh-sz-cn" and calls[-1]["sku_codes"] == ("SKU-A100",)
    assert "SKU-A200" not in follow.model_dump_json()
    assert follow.answer_status == "answered"
    if "预留" in q:
        assert not follow.record_list and not follow.stock_levels
        assert "未找到" in follow.summary or "无匹配" in follow.summary
        assert not any(code in follow.summary for code in ("SKU-A100", "SKU-A200", "SKU-A500"))
    else:
        assert [(r.ref_id, r.warehouse_code) for r in follow.record_list.items] == [("SKU-A100", "SZ-CN")]
    reset = read("重新查全部商品的预留库存。", "inspection", session_id="held")
    assert any(row["sku_code"] == "SKU-A200" and row["reserved"] == 6 for row in reset.stock_levels)


def test_inspection_snapshot_preserves_pairs_but_rechecks_current_amounts(read_inventory, monkeypatch):
    from app.ai import memory
    from app.domains.inventory import operations as inventory

    read, calls = read_inventory
    original = inventory.balances
    first = read("只看有次品库存的商品", "inspection", session_id="pairs")
    expected = {(r.ref_id, r.warehouse_code) for r in first.record_list.items}
    assert ("SKU-A100", "SZ-CN") in expected and ("SKU-A100", "FBA-US-ONT8") not in expected
    assert ("SKU-A200", "FBA-US-ONT8") in expected
    saved = next(iter(memory.get_session_history("u-admin", "admin", "pairs")))["demo_scope"]
    assert {tuple(pair) for pair in saved["inspection_pairs"]} == expected
    assert not {"stock_levels", "reserved", "damaged", "available"} & saved.keys()

    def changed(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        for row in rows:
            row["inspection_hold"] = 0
            row["reserved"] = 1
            row["damaged"] = 3
        return day, rows

    monkeypatch.setattr(inventory, "balances", changed)
    second = read("其中哪些还有次品和预留？", "inspection", session_id="pairs")
    assert {(r["sku_code"], r["warehouse_code"]) for r in second.stock_levels} == expected
    assert all(r["damaged"] == 3 and r["reserved"] == 1 for r in second.stock_levels)
    for call in calls[1:]:
        if call["warehouse_id"] == "wh-fba-us":
            assert "SKU-A100" not in call["sku_codes"]


@pytest.mark.parametrize("q", ["哪些还有次品和预留？", "哪些商品还有次品和预留库存呢，麻烦列一下。"])
def test_inspection_expired_cross_session_and_changed_grants_do_not_read_global(read_inventory, monkeypatch, q):
    from app.ai import memory
    from app.ai.graphs import copilot_graph

    read, calls = read_inventory
    read("只看有待检库存的商品", "inspection", session_id="expires")
    assert read(q, "inspection", session_id="other").answer_status == "clarify"
    rows = memory.get_session_history("u-admin", "admin", "expires")
    assert rows
    with monkeypatch.context() as patch:
        patch.setattr(copilot_graph, "get_session_history", lambda *_: [{**row, "scope": "old"} for row in rows])
        assert read(q, "inspection", session_id="expires").answer_status == "clarify"
    memory.reset_memory_cache()
    assert read(q, "inspection", session_id="expires").answer_status == "clarify"
    assert len(calls) == 1


def test_truncated_inspection_is_never_an_authoritative_selection(read_inventory, monkeypatch):
    from app.domains.inventory import operations as inventory

    read, calls = read_inventory
    original = inventory.balances

    def large(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        return day, [dict(rows[0], sku_code=f"SKU-X{i}") for i in range(21)]

    monkeypatch.setattr(inventory, "balances", large)
    first = read("查询各仓待检库存", "inspection", session_id="truncated")
    assert first.answer_status == "partial" and len(first.stock_levels) == 20
    assert len(project_observations(first, 1)) == 12
    follow = read("哪些还有次品和预留？", "inspection", session_id="truncated")
    assert follow.answer_status == "clarify" and "不完整" in follow.summary and len(calls) == 1


def test_graph_preserves_individual_sales_cutoffs_and_windows(read_inventory, monkeypatch):
    from app.domains.inventory import operations as inventory

    read, _ = read_inventory

    def daily(*args, window=7, **kwargs):
        def fact(day):
            return {"through": day, "rate": 2, "observed": window, "qty": window * 2, "issues": []}

        return inventory.DEMO_DATE, {
            ("sku-a100", "wh-fba-us"): fact("2026-12-10"),
            ("sku-a400", "wh-fba-uk"): fact("2026-12-08"),
        }

    monkeypatch.setattr(inventory, "daily_sales", daily)
    response = read("查询所有产品的库存")
    assert response.data_as_of == "2026-12-08"
    for answer in (response, history_row("查询所有产品的库存", response)["result"]):
        lines = list(project_observations(answer, 3).values())
        west = next(line for line in lines if "SKU-A100 · FBA-US-ONT8" in line)
        assert "销量截至 2026-12-10" in west and "2026-12-08" not in west
        assert any("FBA-UK-BHX4" in line and "销量截至 2026-12-08" in line for line in lines)
        assert any("SZ-CN" in line and "截止日不适用" in line for line in lines)
        assert any("SKU-A200" in line and "销量截至 未知" in line for line in lines)
    for days in (7, 14):
        current = read(f"查A100美西仓按最近{days}天销量预计还能卖几天")
        assert current.stock_levels[0]["sales_window_days"] == days
        assert current.stock_levels[0]["sales_through"] == "2026-12-10"
        assert f"销量窗口 {days} 天" in project_observations(current, 1)["1.1"]
        assert "stock_levels" not in current.model_dump_json()


def test_missing_basis_cannot_borrow_report_date_or_default_window():
    rows = [stock_level(level(available=0, cover_days=0, stock_pool="B_FBA")),
            stock_level(level(sales_through=None, sales_window_days=None, cover_days=None)),
            stock_level(level(wh="SZ-CN", stock_pool="A_LOCAL", sales_window_days=7, sales_through=None))]
    facts = project_observations(result(stock_levels=rows), 1)
    assert "销量窗口 缺失，销量截至 缺失" in facts["1.1"] and "现货覆盖 0 天" in facts["1.1"]
    assert "销量窗口 未知，销量截至 未知" in facts["1.2"] and "现货覆盖未知" in facts["1.2"]
    assert "现货覆盖不适用" in facts["1.3"] and "销量窗口与截止日不适用" in facts["1.3"]
    assert "2026-12-11" not in str(facts)


def test_explicit_inspection_refresh_reapplies_predicate_to_changed_members(read_inventory, monkeypatch):
    from app.domains.inventory import operations as inventory

    read, _ = read_inventory
    first = read("只看有待检库存的商品", "inspection", session_id="refresh")
    assert all(row["sku_code"] != "SKU-A200" for row in first.stock_levels)
    original = inventory.balances

    def changed(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        for row in rows:
            row["inspection_hold"] = int(row["sku_code"] == "SKU-A200")
        return day, rows

    monkeypatch.setattr(inventory, "balances", changed)
    answer = read("重新按上次待检条件查一遍", "inspection", session_id="refresh")
    assert [row["sku_code"] for row in answer.stock_levels] == ["SKU-A200"]


@pytest.mark.parametrize("q", ["其中哪些同时有次品和预留？", "哪些商品还有次品和预留库存呢？"])
def test_inspection_intersection_has_a_positive_control(read_inventory, monkeypatch, q):
    from app.domains.inventory import operations

    read, calls = read_inventory
    read("只看有待检库存的商品", "inspection", session_id="control")
    original = operations.balances

    def now_reserved(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        for row in rows:
            if row["sku_code"] == "SKU-A100" and row["warehouse_code"] == "SZ-CN":
                row.update(reserved=1, available=row["available"] - 1)
        return day, rows

    monkeypatch.setattr(operations, "balances", now_reserved)
    result = read(q, "inspection", session_id="control")
    assert calls[-1]["warehouse_id"] == "wh-sz-cn" and calls[-1]["sku_codes"] == ("SKU-A100",)
    assert [(r["sku_code"], r["warehouse_code"], r["reserved"]) for r in result.stock_levels] == [
        ("SKU-A100", "SZ-CN", 1)
    ]


@pytest.mark.parametrize("q,damaged,reserved,matched,unknown", [
    ("其中哪些同时有次品和预留呢", 1, 0, False, False),
    ("其中哪些同时有次品和预留呢", 1, 2, True, False),
    ("其中哪些有次品或预留", 0, 2, True, False),
    ("其中哪些有次品或预留", None, 1, True, False),
    ("其中哪些有次品和预留", None, 1, False, True),
    ("其中哪些没有次品和预留", 0, 0, True, False),
    ("其中哪些有次品且预留为零", 1, 0, True, False),
    ("其中哪些有次品且预留为零", 1, None, False, True),
])
def test_collection_quantities_use_one_row_and_three_valued_logic(q, damaged, reserved, matched, unknown):
    from app.ai.copilot.stock_selection import select_stock

    row = level(damaged=damaged, reserved=reserved)
    selected = select_stock(q, [(None, row)])
    assert selected.rows == ([(None, row)] if matched else [])
    assert selected.partial is unknown


@pytest.fixture
def collection_reader(read_inventory):
    from app.ai.copilot import stock_followup
    from app.core.database import SessionLocal
    from app.core.security import scheduled_user

    read, calls = read_inventory
    q = "查询所有产品的库存"
    first = history_row(q, read(q))
    calls.clear()
    with SessionLocal() as db:
        user = scheduled_user("u-admin", db)

        def follow(question, *, previous=first, **params):
            return stock_followup.answer(db, user, params, question, [previous])

        yield follow, calls


def test_normal_catalog_does_not_require_an_inspection_snapshot(collection_reader):
    follow, calls = collection_reader
    catalog = result(record_list={"heading": "目录", "items": [
        dict(module="catalog", tab="master", title=code, ref_id=code)
        for code in ("SKU-A100", "SKU-A200")
    ]})
    prior = history_row("商品清单", catalog)
    answer = follow("其中哪些还有次品？", previous=prior)
    assert answer.answer_status == "answered"
    assert {(r.ref_id, r.warehouse_code) for r in answer.record_list.items} == {
        ("SKU-A100", "SZ-CN"), ("SKU-A200", "FBA-US-ONT8"),
    }
    assert calls[-1]["sku_codes"] == ("SKU-A100", "SKU-A200")
    narrowed = follow("其中哪些同时有次品和预留呢？", previous=prior)
    assert [(r.ref_id, r.warehouse_code) for r in narrowed.record_list.items] == [("SKU-A200", "FBA-US-ONT8")]


@pytest.mark.parametrize("days,page,expected", [
    (14, None, 14), (7, None, 7), (30, None, 30), (None, 14, 14), (None, None, 7),
    (21, None, None), (14, 7, None),
])
def test_collection_window_controls_every_read_and_selection(collection_reader, monkeypatch, days, page, expected):
    from app.domains.inventory import operations

    follow, calls = collection_reader
    original = operations.balances

    def controlled_sales(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        window = kwargs["window"]
        for row in rows:
            if row["stock_pool"] == "B_FBA":
                sold = 28 if window == 14 else window
                row.update(available=10, demand_qty=sold, recent_daily_sales=sold / window,
                           cover_days=round(10 / (sold / window), 1), sales_through="2026-12-09")
        return day, rows

    monkeypatch.setattr(operations, "balances", controlled_sales)
    phrase = f"按近{days}天销量，" if days else "，"
    reply = follow(f"这些商品{phrase}哪些库存覆盖不足7天？", sales_window_days=page)
    if expected is None:
        assert reply.answer_status == "clarify" and not calls and not reply.evidence
        return
    assert len(calls) == 3 and {c.get("sales_window_days", 7) for c in calls} == {expected}
    assert reply.answer_status == "answered"
    if expected == 14:
        assert reply.stock_levels and all(r["cover_days"] == 5 and r["stock_pool"] == "B_FBA"
                                          for r in reply.stock_levels)
        for item in reply.record_list.items:
            assert item.stock.window == 14 and item.stock.sales_through == "2026-12-09"
            assert item.stock.window_source == ("page" if days is None else "question")
        assert all("销量窗口 14 天" in text for text in project_observations(reply, 1).values())
    else:
        assert not reply.record_list and not reply.stock_levels


@pytest.mark.parametrize("cause", ["deadline", "read_limit", "tool_timeout"])
@pytest.mark.parametrize("inspection", [False, True])
def test_group_budget_preserves_only_completed_groups(read_inventory, monkeypatch, cause, inspection):
    from app.ai.copilot import stock_followup
    from app.ai.registry import tool_registry
    from app.ai.runtime.budget import ExecutionBudget, budget_scope
    from app.core.database import SessionLocal
    from app.core.security import scheduled_user

    read, calls = read_inventory
    first = read("查询各仓待检库存", "inspection", session_id="budget") if inspection else read("查询所有产品的库存")
    calls.clear()
    now = [0.0]
    budget = ExecutionBudget(seconds=5, max_reads=1 if cause == "read_limit" else 6, clock=lambda: now[0])
    invoke = tool_registry.invoke

    def interrupt(name, **kwargs):
        if name == "get_sku_inventory" and cause == "tool_timeout" and calls:
            raise TimeoutError("internal timeout details")
        value = invoke(name, **kwargs)
        if name == "get_sku_inventory" and cause == "deadline":
            now[0] = 6.0
        return value

    monkeypatch.setattr(tool_registry, "invoke", interrupt)
    with SessionLocal() as db, budget_scope(budget):
        if inspection:
            answer = read("其中哪些还有次品或预留？", "inspection", session_id="budget")
        else:
            answer = stock_followup.answer(db, scheduled_user("u-admin", db), {}, "这些商品的库存呢",
                                           [history_row("全部库存", first)])
    assert len(calls) == 1 and answer.answer_status == "partial"
    assert answer.missing_items and answer.limitations and "internal timeout details" not in answer.summary
    assert answer.evidence and answer.stock_levels
    assert {r["warehouse_code"] for r in answer.stock_levels} == {first.record_list.items[0].warehouse_code}
    if inspection:
        stopped = read("哪些还有次品和预留？", "inspection", session_id="budget")
        assert stopped.answer_status == "clarify" and len(calls) == 1


@pytest.mark.parametrize("status", ["answered", "partial", "denied", "refused", "clarify"])
def test_bounded_summary_never_upgrades_an_upstream_stop(status):
    from app.ai.copilot import facts
    from app.ai.graphs.copilot_graph import _stock_facts, _stock_summary

    partial = status == "partial"
    reason = "时间预算耗尽，广告未查。" if partial else "仅供演示。"
    trace = [{"node": "tool:get_ad_metrics", "status": "timeout", "summary": reason}] if partial else []
    row = level(stock_pool="B_FBA", risk_tag="normal", avg_age_days=8)
    state = dict(question="库存及广告", graph_trace=trace, answer_status=status,
                 tool_outputs={"get_sku_inventory": {"items": [row], "as_of": "2026-12-11"}},
                 limitations=[reason, reason], missing_items=["广告", "广告"] if partial else [],
                 evidence=[evidence()])
    reply = facts.bounded_summary(state, _stock_summary, _stock_facts)
    assert reply["answer_status"] == status
    if status in {"denied", "refused", "clarify"}:
        assert not reply.get("evidence") and "SKU-A100" not in reply.get("summary", "")
        return
    assert reply["evidence"] == state["evidence"] and reply["limitations"].count(reason) == 1
    if partial:
        assert reply["missing_items"] == ["广告"] and reason in reply["summary"]
        assert reply["graph_trace"][0] == trace[0] and reply["graph_trace"][-1]["status"] == "partial"
    else:
        assert reply["graph_trace"][-1]["status"] == "ok"
    state["tool_outputs"]["get_sku_inventory"]["items"] = []
    state["evidence"] = []
    empty = facts.bounded_summary(state, _stock_summary, _stock_facts)
    assert empty["answer_status"] == "partial" and not empty["evidence"]


def test_nested_inspection_uses_one_prepaid_read_and_charges_expansion(read_inventory):
    from app.ai.runtime import ExecutionBudget, budget_scope, tool_tracker_scope

    read, calls = read_inventory
    read("查询各仓待检库存", "inspection", session_id="prepaid")
    calls.clear()
    budget = ExecutionBudget(max_reads=2)
    with budget_scope(budget), tool_tracker_scope():
        budget.consume_read()  # HarnessRunner reserved the parent inspection step.
        answer = read("其中哪些还有次品或预留呢？", "inspection", session_id="prepaid")
    assert budget.reads_used == len(calls) == 2
    assert answer.answer_status == "partial" and "读取次数" in answer.summary


def test_collection_revocation_discards_previously_visible_groups(collection_reader, monkeypatch):
    from app.ai.copilot import product_context

    follow, calls = collection_reader
    original = product_context.verify_user_scope

    def revoke(db, user):
        if calls:
            raise PermissionError("授权已变化")
        original(db, user)

    monkeypatch.setattr(product_context, "verify_user_scope", revoke)
    answer = follow("这些商品的库存呢")
    assert len(calls) == 1 and answer.answer_status == "denied"
    assert not answer.stock_levels and not answer.evidence and not answer.record_list
    assert "SKU-" not in answer.summary


@pytest.mark.parametrize("q,values,matched", [
    ("这些商品中哪些有次品且可用库存为0件？", dict(damaged=1, available=0), True),
    ("这些商品中哪些有次品且可用库存为0件？", dict(damaged=1, available=5), False),
    ("这些商品中哪些有次品且可用库存为0件？", dict(damaged=0, available=0), False),
    ("这些商品中哪些次品至少2件且没有预留？", dict(damaged=2, reserved=0), True),
    ("这些商品中哪些次品至少2件且没有预留？", dict(damaged=2, reserved=6), False),
    ("这些商品中哪些次品至少2件且没有预留？", dict(damaged=1, reserved=0), False),
    ("这些商品中哪些有次品且在途为0件？", dict(damaged=1, inbound=0), True),
    ("这些商品中哪些有次品且在途为0件？", dict(damaged=1, inbound=5), False),
])
def test_collection_combined_quantities_apply_to_the_same_row(q, values, matched):
    from app.ai.copilot.stock_selection import select_stock

    row = level(**values)
    selected = select_stock(q, [(None, row)])
    assert selected.rows == ([(None, row)] if matched else [])
    assert not selected.partial


def test_collection_combined_quantities_never_match_across_rows():
    from app.ai.copilot.stock_selection import select_stock

    rows = [
        level(code="SKU-X", damaged=1, available=7),
        level(code="SKU-Y", damaged=0, available=0),
    ]
    selected = select_stock("这些商品中哪些有次品且可用库存为0件？", [(None, row) for row in rows])
    assert not selected.rows


@pytest.mark.parametrize("q,values,matched", [
    ("其中哪些次品至少2件或预留为0件", dict(damaged=3, reserved=6), True),
    ("其中哪些次品至少2件或预留为0件", dict(damaged=1, reserved=0), True),
    ("其中哪些次品至少2件或预留为0件", dict(damaged=1, reserved=6), False),
    ("其中哪些没有次品或没有预留", dict(damaged=0, reserved=2), True),
    ("其中哪些没有次品或没有预留", dict(damaged=1, reserved=0), True),
    ("其中哪些没有次品或没有预留", dict(damaged=1, reserved=2), False),
])
def test_collection_or_and_repeated_negation_keep_three_valued_logic(q, values, matched):
    from app.ai.copilot.stock_selection import select_stock

    row = level(**values)
    assert select_stock(q, [(None, row)]).rows == ([(None, row)] if matched else [])


@pytest.mark.parametrize("damaged,reserved,inbound,matched", [
    (0, 1, 0, True), (0, 1, 5, False), (1, 0, 0, True), (0, 0, 0, False),
])
def test_collection_parenthesized_mixed_conditions_have_one_meaning(damaged, reserved, inbound, matched):
    from app.ai.copilot.stock_selection import select_stock

    row = level(damaged=damaged, reserved=reserved, inbound=inbound)
    q = "其中哪些（有次品或预留）且在途为0件"
    assert select_stock(q, [(None, row)]).rows == ([(None, row)] if matched else [])


@pytest.mark.parametrize("q", [
    "其中哪些有次品或预留且在途为0件",
    "其中哪些有次品且库龄超过三年",
])
def test_collection_unclear_or_unparseable_conditions_clarify(q):
    from app.ai.copilot.stock_selection import select_stock

    with pytest.raises(ValueError):
        select_stock(q, [(None, level(damaged=1, reserved=1, inbound=0))])


def test_collection_window_and_inbound_filter_both_control_selection(collection_reader, monkeypatch):
    from app.domains.inventory import operations

    follow, calls = collection_reader
    original = operations.balances
    inbound_present = {"value": True}

    def controlled_sales(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        window = kwargs["window"]
        for row in rows:
            if row["stock_pool"] == "B_FBA":
                sold = 28 if window == 14 else window
                positive = inbound_present["value"] and row["sku_code"] == "SKU-A100" and row["warehouse_id"] == "wh-fba-us"
                row.update(available=10, demand_qty=sold, recent_daily_sales=sold / window,
                           cover_days=round(10 / (sold / window), 1), sales_through="2026-12-09",
                           inbound=1 if positive else 0)
        return day, rows

    monkeypatch.setattr(operations, "balances", controlled_sales)
    q = "这些商品按近14天销量，哪些库存覆盖不足7天且在途大于0件？"
    answer = follow(q)
    assert len(calls) == 3 and {c.get("sales_window_days") for c in calls} == {14}
    assert {(r["sku_code"], r["warehouse_code"]) for r in answer.stock_levels} == {("SKU-A100", "FBA-US-ONT8")}
    inbound_present["value"] = False
    flipped = follow(q)
    assert len(calls) == 6 and {c.get("sales_window_days") for c in calls} == {14}
    assert flipped.answer_status == "answered" and not flipped.stock_levels


def test_collection_window_survives_restock_risk_wording(collection_reader, monkeypatch):
    from app.domains.inventory import operations

    follow, calls = collection_reader
    original = operations.balances

    def controlled_sales(*args, **kwargs):
        day, rows = original(*args, **kwargs)
        window = kwargs["window"]
        for row in rows:
            if row["stock_pool"] == "B_FBA":
                sold = 28 if window == 14 else window
                row.update(available=10, demand_qty=sold, recent_daily_sales=sold / window,
                           cover_days=round(10 / (sold / window), 1), sales_through="2026-12-09")
        return day, rows

    monkeypatch.setattr(operations, "balances", controlled_sales)
    answer = follow("这些商品按近14天销量，哪些库存覆盖不足7天需要补货？")
    assert len(calls) == 3 and {c.get("sales_window_days") for c in calls} == {14}
    assert answer.answer_status == "answered"
    assert answer.stock_levels and all(r["cover_days"] == 5 for r in answer.stock_levels)


def test_overseas_scope_excludes_domestic_pairs_before_missing(collection_reader):
    follow, calls = collection_reader
    answer = follow("这些商品只看海外仓的库存")
    assert answer.answer_status == "answered"
    assert not answer.missing_items
    assert {(r["sku_code"], r["warehouse_code"]) for r in answer.stock_levels} == {
        ("SKU-A100", "FBA-US-ONT8"), ("SKU-A200", "FBA-US-ONT8"), ("SKU-A300", "FBA-US-ONT8"),
        ("SKU-A400", "FBA-UK-BHX4"), ("SKU-A500", "FBA-US-ONT8"),
    }
    assert {call["warehouse_id"] for call in calls} == {"wh-fba-us", "wh-fba-uk"}
    assert len(answer.evidence) == 5 and all("SZ-CN" not in item.metric for item in answer.evidence)


def test_inventory_quantity_filter_is_not_a_product_name():
    from app.ai.copilot import demo
    from app.ai.copilot.stock_selection import structured_inventory_filter

    assert demo.product(None, None, "只看次品库存至少3件的商品", set()) is None
    assert demo.product(None, None, "次品库存至少3件", set()) is None
    assert demo.product(None, None, "只看库存覆盖不足7天的商品", set()) is None
    assert not structured_inventory_filter("我想查桌面双层金属收纳架-黑色的库存")
    assert not structured_inventory_filter("黑色2米瑜伽垫库存")
