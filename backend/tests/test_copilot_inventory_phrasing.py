"""Inventory routing, authorized follow-ups and decision audit regressions."""

import json

import pytest
from fastapi.testclient import TestClient

from app.ai import meter
from app.ai.copilot import orchestrator
from app.core.config import settings
from app.main import app


ORIGINAL = "帮我先查一下库存吧"


@pytest.fixture
def dialogue(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    monkeypatch.setattr(settings, "model_channel", "mock")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:1/v1")
    replies = []
    client = TestClient(app)

    def simulate(*args, **kwargs):
        state, text = replies.pop(0)
        req = meter.active.get()
        req.record(req.reserve(), "local-test", 0, 5, state)
        return text, "mock:local-test" if state == "ok" else "deterministic-fallback"

    monkeypatch.setattr(orchestrator, "invoke_qwen_text", simulate)

    def ask(question, *tools, actor="admin", sid="inventory-scope", **params):
        replies.extend(("ok", json.dumps({"tool": t})) if isinstance(t, str) else t for t in tools)
        response = client.post("/api/ai/chat", headers={"X-Demo-User": actor},
                               json=dict(question=question, session_id=sid, **params))
        assert response.status_code == 200, response.text[:300]
        data = response.json()
        assert not data.get("draft_ref") and not replies
        return data

    return ask


def pairs(data):
    return {(row["ref_id"], row["warehouse_code"]) for row in data["record_list"]["items"]}


def test_filtered_stock_followup_is_the_next_selection(dialogue, monkeypatch):
    monkeypatch.setattr(orchestrator.nl2sql, "generate_sql", lambda *_: (
        "SELECT sku, store, currency, attribution_window, SUM(spend) FROM ads "
        "GROUP BY sku, store, currency, attribution_window ORDER BY SUM(spend) DESC", "mock:local-test"))
    result = dialogue("近 7 天按 SKU 汇总广告花费，按花费降序")
    assert len({r[result["sql_result"]["columns"].index("SKU")] for r in result["sql_result"]["rows"]}) == 4
    risk = dialogue("这些商品中哪些有断货风险？")
    expected = {("SKU-A100", "FBA-US-ONT8"), ("SKU-A400", "FBA-UK-BHX4")}
    assert pairs(risk) == expected and len(risk["record_list"]["items"]) == 2
    assert "2 款商品有断货风险" in risk["record_list"]["heading"]
    assert all(k not in str([risk["summary"], risk["evidence"], risk["record_list"]])
               for k in ("SKU-A300", "SKU-A200", "SZ-CN"))
    assert pairs(dialogue("这些商品的库存怎么样？")) == expected


@pytest.mark.parametrize("q,expected", [
    ("这些商品里哪些没有在途库存？", {"SKU-A100", "SKU-A200", "SKU-A500"}),
    ("这些商品中哪些是滞销的？", {"SKU-A500"}),
    ("这些商品里哪些现货覆盖不足14天？", {"SKU-A100", "SKU-A300", "SKU-A400"}),
])
def test_filter_reuses_only_selected_warehouse_rows(dialogue, q, expected):
    assert dialogue(ORIGINAL)["model_audit"]["calls"] == 0
    filtered = dialogue(q)
    assert {sku for sku, _ in pairs(filtered)} == expected
    if "没有在途" in q:
        assert all(row["stock"]["inbound"] == 0 for row in filtered["record_list"]["items"])


def test_filter_unknowns_and_empty_are_distinct():
    from app.ai.copilot.stock_selection import select_stock
    row = dict(stock_pool="B_FBA", sku_code="SKU-A100", cover_days=None)
    q = "这些商品中哪些有断货风险？"
    assert select_stock(q, [(None, row)]).partial
    result = select_stock(q, [(None, dict(row, cover_days=7))])
    assert not result.partial and not result.rows and "未发现" in result.heading
    assert select_stock(q, [(None, dict(row, stock_pool="A_LOCAL"))]).partial


@pytest.mark.parametrize("question", [
    "我想查桌面双层金属收纳架-黑色的库存",
    "展示桌面双层金属收纳架-黑色的库存",
])
def test_named_sku_answer_and_scoped_questions(dialogue, question):
    previous = dialogue("查询所有产品的库存", "stock", "finish", sid="named-stock")
    assert len({sku for sku, _ in pairs(previous)}) > 1
    data = dialogue(question, "stock", "finish", sid="named-stock")
    assert any(s["node"] == "catalog_match" and "SKU-A100" in s["summary"] for s in data["graph_trace"])
    assert pairs(data) == {("SKU-A100", "SZ-CN"), ("SKU-A100", "FBA-US-ONT8")}
    assert "stock_levels" not in data
    lead = data["record_list"]["heading"]
    assert all(value in lead for value in ("合计 25 件", "FBA 可售 18 件", "在途 20 件"))
    by_wh = {item["warehouse_code"]: item["stock"] for item in data["record_list"]["items"]}
    fba, local = by_wh["FBA-US-ONT8"], by_wh["SZ-CN"]
    assert fba["product"] == "桌面双层金属收纳架-黑色"
    assert fba["sales_through"] == "2026-12-10" and fba["business_day"] == "2026-12-11"
    assert fba["cover"] == 3.4 and fba["risk"] == "stockout_critical"
    assert "2026-12-14" in fba["outlook"] and "5.6 天" in fba["outlook"]
    assert local["local"] and local["cover"] is None and not local["outlook"]
    assert "现货覆盖 未知" not in data["summary"]
    questions = data["follow_up_questions"]
    assert len(questions) == 3 and all("SKU-A100" in text for text in questions)
    assert "赶上" in questions[0] and "补多少" in questions[1] and "销量" in questions[2]
    timing = dialogue(questions[0], "stock", "finish", sid="named-stock")
    assert "预计赶不上" in timing["record_list"]["heading"]


def test_local_only_answer_and_unknown_variant(dialogue):
    data = dialogue("SKU-A100 深圳仓库存", actor="wh_wang")
    assert data["model_audit"]["calls"] == 0
    assert pairs(data) == {("SKU-A100", "SZ-CN")}
    assert "FBA 可售 18" not in str(data)
    assert not any("补多少" in q or "利润" in q or "广告" in q for q in data["follow_up_questions"])
    missing = dialogue("展示桌面双层金属收纳架-紫色的库存", "stock")
    assert missing["answer_status"] == "clarify" and not missing["follow_up_questions"]


def test_stock_missing_fields_and_shared_warehouse():
    from app.ai.copilot.facts import stock_display, stock_lead
    row = dict(sku_code="SKU-X", warehouse_code="TEST", stock_pool="B_FBA",
               available=None, inbound=None, cover_days=None)
    assert "待核实" in stock_lead([row]) and "0 件" not in stock_lead([row])
    assert "无法估算" in stock_display(row).outlook
    assert "避免重复合计" in stock_lead([row, row])


def test_old_record_list_needs_no_stock_fields():
    from app.ai.schemas import CopilotRecordList
    legacy = CopilotRecordList.model_validate(dict(heading="分仓库存", items=[
        dict(module="inventory", tab="balances", ref_id="SKU-X", title="SKU-X", detail="可用 3 件")
    ]))
    assert legacy.items[0].stock is None and legacy.items[0].detail == "可用 3 件"


@pytest.mark.parametrize("question,expected,tool", [
    ("帮我查一下“桌面双层金属收纳架-黑色”的库存", "SKU-A100", "stock"),
    ("我想查桌面双层金属收纳架 — 黑色的库存", "SKU-A100", "stock"),
    ("我想查桌面双层金属收纳架-黑色的库存一共多少件", "SKU-A100", "stock"),
    ("查一下美国仓的厨房硅胶垫库存", "SKU-A200", "stock"),
    ("查一下加厚防滑耐高温厨房硅胶垫 - 灰色的销量", "SKU-A200", "sales"),
    ("查看反光防爆冲伸缩宠物牵引绳（5米）的库存", "SKU-A300", "stock"),
    ("帮我查库存：旅行收纳袋", "SKU-A400", "stock"),
    ("查一下库存里的黑色桌面收纳架", "SKU-A100", "stock"),
    ("查一下商品「保温杯吸管硅胶保护套配件套装」的库存", "SKU-A500", "stock"),
])
def test_name_punctuation_and_scope(dialogue, question, expected, tool):
    data = dialogue(question, tool, "finish")
    assert data["answer_status"] == "answered", data["summary"]
    assert {item["ref_id"] for item in data["record_list"]["items"]} == {expected}
    if "美国仓" in question:
        assert pairs(data) == {(expected, "FBA-US-ONT8")}


@pytest.mark.parametrize("question", [
    "我想查桌面双层金属收纳架（紫色）的库存", "查一下收纳的库存", "查一下这个商品的库存",
    "查一下宠物牵引绳（15米）的库存", "查一下美国仓的旅行收纳袋库存",
    "查询一下白色收纳架有没有库存",
])
def test_uncertain_name_never_lists_everything(dialogue, question):
    data = dialogue(question, "stock")
    assert data["answer_status"] == "clarify" and not data.get("record_list"), data["summary"]


def test_named_warehouse_grouping(dialogue, monkeypatch):
    monkeypatch.setattr(orchestrator.nl2sql, "generate_sql", lambda *_: (
        "SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse", "mock:local-test"))
    answer = dialogue("按仓库统计桌面双层金属收纳架（黑色）的可用库存")
    assert answer["route"] == "nl2sql"
    table = answer["sql_result"]
    assert {r["ref_id"] for group in table["details"] for r in group["items"]} == {"SKU-A100"}
    assert sum(float(row[-1]) for row in table["rows"]) == 25


@pytest.mark.parametrize("subject,status", [
    ("桌面双层金属收纳架-黑色", "answered"),
    ("桌面双层金属收纳架（紫色）", "clarify"),
])
def test_plan_cannot_drop_named_subject(dialogue, subject, status):
    tasks = [{"id": 1, "tool": "stock", "quote": "库存"}, {"id": 2, "tool": "sales", "quote": "销量"}]
    result = dialogue(f"我想查{subject}的库存和销量",
                      ("ok", json.dumps({"tool": "plan", "tasks": tasks, "next": 1}, ensure_ascii=False)),
                      ("ok", '{"tool":"next","next":2}'), "finish")
    assert result["answer_status"] == status
    if status == "answered":
        assert len(result["copilot_parts"]) == 2
        for part in result["copilot_parts"]:
            assert {item["ref_id"] for item in part["record_list"]["items"]} == {"SKU-A100"}
    else:
        assert not result["copilot_parts"] and not result.get("record_list")


@pytest.mark.parametrize("question", [ORIGINAL, "麻烦你先帮我看看现在的库存", "先查一下库存吧", "请给我看一下可用库存"])
def test_inventory_words_are_not_products(dialogue, question):
    data = dialogue(question)
    assert data["answer_status"] == "answered" and data["model_audit"]["calls"] == 0
    assert "未匹配" not in data["summary"] and "断货风险" in data["summary"]
    assert ("SKU-A100", "FBA-US-ONT8") in pairs(data)
    assert len({sku for sku, _ in pairs(data)}) == 5


@pytest.mark.parametrize("question,tool", [
    ("我让你检查，有哪些商品快卖完了", "stock"),
    ("有哪些商品快卖完了？", "product"),
    ("帮我检查一下哪些商品库存快没了", "stock"),
    ("哪几款产品即将售罄？", "stock"),
])
def test_near_sellout_uses_stockout_filter(dialogue, question, tool):
    expected = dialogue("哪些商品快断货了？", "stock", sid="reference")
    dialogue("A300 快卖完了吗？", "stock")
    result = dialogue(question, tool)
    assert result["answer_status"] == "answered"
    assert "现货覆盖不足 7 天" in result["summary"]
    assert pairs(result) == pairs(expected)
    assert ("SKU-A100", "FBA-US-ONT8") in pairs(result)
    assert ("SKU-A100", "SZ-CN") not in pairs(result)


def test_sellout_keeps_explicit_filters_and_rejects_unknown_product(dialogue):
    result = dialogue("美国仓哪些商品快卖光了？", ("timeout", ""))
    assert pairs(result) == {("SKU-A100", "FBA-US-ONT8")}
    missing = dialogue("紫色月球杯快卖完了吗？", "stock")
    assert missing["answer_status"] == "clarify" and not missing.get("record_list")


@pytest.mark.parametrize("state,raw,reason", [
    ("ok", "bad-json", "格式未通过校验"),
    ("ok", '{"tool":"unlisted"}', "所选步骤"),
    ("timeout", "", "调用超时"),
    ("429", "", "服务限流"),
    ("connection", "", "连接模型服务失败"),
    ("empty", "", "空内容"),
])
def test_call_outcome_and_adoption_are_separate(dialogue, state, raw, reason, monkeypatch):
    # Exercise the planner explicitly. Exact inventory now skips it in normal use.
    monkeypatch.setattr(orchestrator.answer_modes, "direct_reader", lambda q: None)
    data = dialogue(ORIGINAL, (state, raw))
    audit = data["model_audit"]
    assert data["answer_status"] == "answered" and pairs(data)
    assert audit["calls"] == 1 and audit["failures"] == int(state != "ok") and not audit["adopted"]
    trace = data["graph_trace"]
    assert reason in trace[0]["summary"] and trace[0]["status"] == "fallback"
    assert all(step["summary"] != "unknown" for step in trace)
    assert any(step["node"] == "tool:get_sku_inventory" for step in trace)


@pytest.mark.parametrize("count", [1, 2])
def test_limited_ranking_remains_limited_after_chat(dialogue, monkeypatch, count):
    monkeypatch.setattr(orchestrator.nl2sql, "generate_sql", lambda *_: (
        "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency "
        f"ORDER BY SUM(quantity) DESC LIMIT {count}", "mock:local-test"))
    table = dialogue(f"美国站最近七天销量前{count}名", "sql", "finish")["sql_result"]
    expected = {row[table["columns"].index("SKU")] for row in table["rows"]}
    assert len(expected) == count
    dialogue("你好", ("ok", '{"tool":"chat","answer":"你好！"}'))
    for q in (ORIGINAL, "查一下他们的库存，看一下有哪些需要补充的"):
        result = dialogue(q)
        selected = expected if q == ORIGINAL else expected & {"SKU-A100"}
        assert {sku for sku, _ in (pairs(result) if result["record_list"] else [])} == selected
        assert result["model_audit"]["calls"] == 0
        if result["record_list"]:
            assert all(wh != "FBA-UK-BHX4" for _, wh in pairs(result))
        else:
            assert result["answer_status"] == "answered" and "未发现" in result["summary"]
        assert any(step["node"] == "tool:get_sku_inventory" for step in result["graph_trace"])
    reset = dialogue("我想让你查询所有产品的库存", "stock", "finish")
    assert len({sku for sku, _ in pairs(reset)}) == 5


def test_filters_and_missing_references(dialogue):
    assert dialogue("查一下他们的库存")["answer_status"] == "clarify"
    missing = dialogue("帮我先查一下紫色月球杯的库存", "stock")
    assert missing["answer_status"] == "clarify" and not missing.get("record_list")
    scoped = dialogue(ORIGINAL, actor="wh_wang", sku_code="SKU-A100")
    assert pairs(scoped) == {("SKU-A100", "SZ-CN")}
    assert dialogue("查一下他们的库存", sid="another-session")["answer_status"] == "clarify"
