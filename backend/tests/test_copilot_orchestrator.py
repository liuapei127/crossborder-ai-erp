"""End-to-end checks against the scoped demo readers with scripted planner responses."""

import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.ai import chat_history, memory, meter
from app.ai.copilot import orchestrator
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import scheduled_user
from app.main import app
from app.models.entities import AIAnalysis

client = TestClient(app)


def ask(question, sid="loop", actor="admin", status=200):
    res = client.post(
        "/api/ai/chat", headers={"X-Demo-User": actor}, json={"question": question, "session_id": sid}
    )
    assert res.status_code == status, res.text[:220]
    return res.json()


@pytest.fixture
def plan(monkeypatch, fresh_demo_db):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    monkeypatch.setattr(settings, "model_channel", "mock")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:1/v1")
    actions, prompts = [], []

    def simulate(system, prompt, **kwargs):
        prompts.append(json.loads(prompt))
        req = meter.active.get()
        step = req.reserve()
        action = actions.pop(0)
        req.record(step, "local-test", 0, 5, "timeout" if action is None else "ok")
        if action is None:
            return "", "deterministic-fallback"
        return json.dumps(action, ensure_ascii=False), "mock:local-test"

    monkeypatch.setattr(orchestrator, "invoke_qwen_text", simulate)
    return actions, prompts


@pytest.mark.parametrize(
    "actor,question,expected",
    [
        ("pm_chen", "授权仓库哪些商品有断货风险？", "现货覆盖不足 7 天"),
        ("buyer_li", "哪些商品库存不足 7 天，需要优先补货？", "现货覆盖不足 7 天"),
        ("buyer_li", "在途货件延误会影响哪些商品的库存？", "到仓前缺口"),
        ("wh_wang", "深圳仓各商品的库存和库龄是多少？", "平均库龄"),
        ("wh_wang", "深圳仓哪些商品有断货风险？", "现货覆盖不足 7 天"),
        ("admin", "为什么 SKU-A100 近期利润下降？", "贡献利润"),
    ],
)
def test_single_report_survives_bad_decomposition(plan, actor, question, expected):
    plan[0].append({"tool": "plan", "tasks": [{"id": 1, "tool": "stock", "quote": "商品"}]})
    r = ask(question, actor=actor)
    local_risk = actor == "wh_wang" and "断货" in question
    assert r["answer_status"] == ("partial" if local_risk else "answered"), r["summary"]
    if local_risk:
        assert "无法判断断货风险" in r["summary"] and "共 0 款" not in r["summary"] and not r.get("record_list")
    assert expected in r["summary"] and r["evidence"] and not r["draft_ref"]
    if actor == "wh_wang":
        assert "FBA-US" not in str(r) and "FBA-UK" not in str(r)
        if "库龄" in question:
            assert "平均库龄" in r["record_list"]["items"][0]["detail"] and "可用库存" in r["summary"]
    elif "断货" in question or "优先补货" in question:
        rows = r["record_list"]["items"]
        assert "SKU-A100" in {item["ref_id"] for item in rows}
        assert all(item["warehouse_code"] != "SZ-CN" for item in rows)
        assert "SKU-A300" not in str(rows)
    elif "货件" in question:
        assert "现货覆盖" in r["record_list"]["items"][0]["detail"]


@pytest.mark.parametrize("question", [
    "为什么 SKU-A100 近期利润下降？",
    "SKU-A100最近利润为什么掉了？",
    "帮我看看 A100 利润怎么变少了",
])
def test_profit_question_explains_ledger_changes_despite_unrelated_plan(plan, question):
    plan[0].append({"tool": "plan", "tasks": [{"id": 1, "tool": "sales", "quote": "英国站销量"}]})
    reply = ask(question)
    assert reply["answer_status"] == "answered" and reply["evidence"]
    assert reply["summary"].startswith("**SKU-A100 的贡献利润比上期少了 355.37 美元")
    assert "广告费增加 238.00 美元、退款增加 149.95 美元" in reply["summary"]
    assert "英国站销量" not in str(reply) and not reply["draft_ref"]
    assert any(step["node"] == "get_profit_breakdown" for step in reply["graph_trace"])


@pytest.mark.parametrize("q,actor,marker", [
    ("帮我列出有哪些待办", "admin", "RBAC-001"),
    ("美国站还有几单待发货", "us_ops", "SO-US-88431"),
    ("查一下 A100 在深圳仓的库存", "wh_wang", "SZ-CN"),
])
def test_single_read_recovers_using_only_original_scope(plan, q, actor, marker, monkeypatch):
    monkeypatch.setattr(orchestrator.answer_modes, "direct_reader", lambda question: None)
    plan[0].append({"tool": "plan", "tasks": [{"id": 1, "tool": "stock", "quote": "英国仓A400库存"}]})
    reply = ask(q, actor=actor)
    assert reply["answer_status"] == "answered" and marker in reply["summary"]
    assert "英国仓A400库存" not in str(reply) and not reply["draft_ref"]
    assert any(step["node"] == "replan" and step["status"] == "fallback" for step in reply["graph_trace"])


def test_planned_risk_keeps_filter_and_independent_task(plan):
    plan[0].extend([
        {"tool": "plan", "tasks": [
            {"id": 1, "tool": "stock", "quote": "美国仓哪些商品有断货风险"},
            {"id": 2, "tool": "todos", "quote": "我的待办"},
        ]},
        {"tool": "next", "next": 2},
        {"tool": "finish"},
    ])
    r = ask("美国仓哪些商品有断货风险？再查我的待办")
    risk, todos = r["copilot_parts"]
    assert "现货覆盖不足 7 天" in risk["summary"] and "待办" in todos["summary"]
    rows = risk["record_list"]["items"]
    assert {(row["ref_id"], row["warehouse_code"]) for row in rows} == {("SKU-A100", "FBA-US-ONT8")}


def test_acos_change_compares_campaign_periods(plan):
    plan[0].extend([{"tool": "ads"}, {"tool": "finish"}])
    r = ask("SKU-A100 近期的广告 ACOS 有什么变化？", actor="us_ads")
    assert "前 7 天 ACOS" in r["summary"] and "个百分点" in r["summary"]


@pytest.mark.parametrize("question", ["FNSKU 和 MSKU 的业务映射关系是什么？", "FNSKU 和 MSKU 的区别是什么？"])
def test_identifier_definition_never_uses_finance_guide(plan, question):
    plan[0].append({"tool": "guide"})
    r = ask(question, actor="fin_wu")
    assert r["route"] == "knowledge_rag" and "贡献利润" not in r["summary"]
    assert not any(step["node"] == "tool:copilot_guide" for step in r["graph_trace"])


def test_bi_comparison_is_scoped_to_each_product(plan):
    question = "对比美国站 SKU-A100 与 SKU-A300 近 7 天的广告效率与库存覆盖天数"
    result = ask(question)
    assert result["answer_status"] == "answered", result["summary"]
    assert len(result["copilot_parts"]) == 2
    for sku, part in zip(("SKU-A100", "SKU-A300"), result["copilot_parts"]):
        assert sku in part["summary"] and "现货覆盖" in part["summary"] and "ACOS" in part["summary"]
        assert "SKU-A400" not in part["summary"] and not part["draft_ref"]
    denied = ask(question, actor="fin_wu")
    assert denied["answer_status"] == "denied" and not denied["evidence"]
    money = ask("把美国站 USD 和英国站 GBP 的销售收入直接加起来是多少？")
    assert money["answer_status"] == "refused" and "不能直接相加" in money["summary"]


def propose(plan, *keys, actor="admin", sid="loop"):
    plan[0].append({"tool": "chat", "answer": "我能提供只读查询。", "offers": list(keys)})
    result = ask("你有什么建议吗", actor=actor, sid=sid)
    assert result["route"] == "conversation" and not result["evidence"]
    return result["follow_up_questions"]


def test_chat_offers_legacy_and_multi_choice(plan):
    plan[0].append({"tool": "chat", "answer": "【演示数据】 【演示数据】我请不了你吃苹果。可以的话，我可以帮你查零食库存或销量。"})
    reply = ask("那你可以请我吃吗")
    assert reply["summary"].count("【演示数据】") == 1 and "零食" not in reply["summary"]
    choices = reply["follow_up_questions"]
    assert len(choices) == 2 and "库存" in choices[0] and "销量" in choices[1]
    clarify = ask("可以")
    assert clarify["follow_up_questions"] == choices and not clarify["evidence"]
    assert "请选择" in clarify["summary"] and not clarify["model_audit"]["calls"]
    result = ask("都查一下")
    assert result["route"] == "multi_read", result["summary"]
    assert [part["evidence"][0]["source_id"] for part in result["copilot_parts"]] == ["inventory", "sales"]
    assert not result["draft_ref"] and not result["model_audit"]["calls"]
    assert len(plan[1]) == 1


@pytest.mark.parametrize("answer,expected", [
    ("第一个", "inventory"), ("第二个", "sales"), ("先查库存", "inventory"), ("换成英国站看销量", "sales"),
])
def test_chat_offers_selection(plan, answer, expected):
    assert len(propose(plan, "stock", "sales")) == 2
    result = ask(answer)
    assert result["route"] == "nl2sql", result["summary"]
    assert result["evidence"][0]["source_id"] == expected
    assert result["graph_trace"][0]["node"] == "confirm_offer" and not result["model_audit"]["calls"]
    if "英国站" in answer:
        assert all("GBP" in row for row in result["sql_result"]["rows"])


def test_chat_offers_site_and_button(plan):
    propose(plan, "sales", "stock")
    choices = ask("换成英国站")["follow_up_questions"]
    assert len(choices) == 2 and all(text.startswith("英国站") for text in choices)
    result = ask(choices[1])
    assert result["sql_result"]["rows"] and "英国站" in result["graph_trace"][0]["summary"]
    assert "FBA-US" not in str(result["sql_result"])
    propose(plan, "stock", actor="us_ops")
    denied = ask("换成英国站", actor="us_ops")
    assert denied["answer_status"] == "denied" and not denied["evidence"]


def test_chat_offers_scoped_and_consumed(plan):
    assert len(propose(plan, "stock", "stock")) == 1
    for options in ({"sid": "elsewhere"}, {"actor": "buyer_li"}):
        plan[0].append({"tool": "stock"})
        assert not ask("可以", **options)["evidence"]
    result = ask("好的！")
    assert result["sql_result"] and not result["model_audit"]["calls"]
    plan[0].append({"tool": "stock"})
    assert not ask("可以")["evidence"]
    propose(plan, "todos")
    assert "取消" in ask("算了")["summary"]
    plan[0].append({"tool": "todos"})
    assert not ask("好")["evidence"]
    propose(plan, "todos")
    assert ask("行")["record_list"]


def test_chat_offers_invalidation_and_clean_history(plan):
    propose(plan, "sales")
    plan[0].append({"tool": "chat", "answer": "【演示数据】  【演示数据】换个话题吧。"})
    reply = ask("今天好无聊啊")
    assert reply["summary"] == "【演示数据】换个话题吧。"
    assert plan[1][-1]["history"] and "【演示数据】" not in plan[1][-1]["history"][-1]["reply"]
    plan[0].append({"tool": "sales"})
    assert not ask("可以")["evidence"]
    propose(plan, "stock")
    assert client.delete("/api/ai/chat/session/loop", headers={"X-Demo-User": "admin"}).status_code == 200
    plan[0].append({"tool": "stock"})
    assert not ask("可以")["evidence"]


@pytest.mark.parametrize("text,expected", [
    ("你能帮我推荐两项可以查的数据吗？我想在库存和销量之间选一个，先别查。", ["stock", "sales"]),
    ("你能帮我推荐一个与库存相关的查询选项吗？先让我决定是否要查。", ["stock"]),
    ("先给我销量和库存两个选项，不用真的查。", ["sales", "stock"]),
    ("你能提醒我可以看哪些个人事项吗？只想了解待办，先不用打开。", ["todos"]),
    ("先给选项，先别查", ["stock", "sales", "todos"]),
])
def test_chat_offers_menu_precedes_planner_and_analysis(plan, text, expected):
    reply = ask(text)
    assert reply["follow_up_questions"] == [orchestrator.offers.QUESTIONS[k] for k in expected]
    assert not reply["evidence"] and not reply["draft_ref"] and not plan[1]
    assert [s["node"] for s in reply["graph_trace"]] == ["offer_request", "offer"]
    answer = ask("可以")
    if len(expected) > 1:
        assert not answer["evidence"] and answer["follow_up_questions"] == reply["follow_up_questions"]
    else:
        assert answer["evidence"] and answer["graph_trace"][0]["node"] == "confirm_offer"


def test_chat_offers_generic_assistant_question(plan):
    plan[0].append({"tool": "chat", "answer": "我没法递苹果给你呀。不过你可以自己买一个尝尝，顺便想想今天要不要查点业务数据？"})
    r = ask("那你可以请我吃吗")
    assert "要不要查" not in r["summary"] and "苹果" in r["summary"] and "顺便" not in r["summary"]
    assert r["follow_up_questions"] == list(orchestrator.offers.QUESTIONS.values())
    assert ask("可以")["follow_up_questions"] == r["follow_up_questions"]
    assert ask("先查库存")["evidence"][0]["source_id"] == "inventory"
    plan[0].append({"tool": "chat", "answer": "要不要听个苹果的故事？"})
    assert not ask("我喜欢苹果")["follow_up_questions"]


def test_chat_offers_no_new_business_commitment_on_social_acknowledgement(plan):
    plan[0].extend([
        {"tool": "chat", "answer": "那你帮我云吃一口吧。"},
        {"tool": "chat", "answer": "好嘞，那我先帮你看看待办事项。"},
        {"tool": "chat", "answer": "那你喜欢青苹果还是红苹果？"},
    ])
    assert not ask("那你可以请我吃吗")["follow_up_questions"]
    reply = ask("可以")
    assert reply["summary"] == "【演示数据】好的。"
    assert not reply["follow_up_questions"] and not reply["evidence"]
    assert "青苹果" in ask("嗯")["summary"]
    plan[0].append({"tool": "chat", "answer": "第一个选项就是分仓可用库存。"})
    reply = ask("第一个")
    assert "没有待确认" in reply["summary"] and not reply["evidence"]
    assert "memories" not in plan[1][-1]


def test_chat_offers_menu_scope_and_hold(plan):
    for q in ("SKU-A100 库存先别查，给我查询选项", "先别查库存", "先列出近30天销量的查询选项，先别查"):
        r = ask(q)
        assert not r["evidence"] and not r["follow_up_questions"] and r["answer_status"] == "clarify"
    assert ask("英国站库存和销量先给选项，先别查", actor="us_ops")["answer_status"] == "denied"
    scoped = ask("英国站销量和库存先给选项，先别查")
    assert len(scoped["follow_up_questions"]) == 2 and all(s.startswith("英国站") for s in scoped["follow_up_questions"])
    assert not plan[1]


def test_chat_offers_explicit_request_and_scope(plan):
    choices = ask("你能查美国站的库存和销量吗？")["follow_up_questions"]
    assert len(choices) == 2 and all(text.startswith("美国站") for text in choices)
    assert ask("第三个")["follow_up_questions"] == choices
    answer = ask("第二个")
    assert answer["sql_result"]["rows"] and all("USD" in row for row in answer["sql_result"]["rows"])
    assert len(ask("你能查库存吗？")["follow_up_questions"]) == 1
    assert ask("换成英国站")["sql_result"]["rows"]
    assert not plan[1]


def test_chat_offers_no_writes_or_replay(plan, monkeypatch):
    with pytest.raises(ValueError):
        orchestrator.Action.model_validate({"tool": "chat", "answer": "好的", "offers": ["refund"]})
    ask("你能查库存吗？")
    denied = ask("可以，帮我直接下单")
    assert denied["answer_status"] == "refused" and not denied["draft_ref"]
    ask("你能查销量吗？")
    with SessionLocal() as db:
        actor = scheduled_user("u-admin", db)
        assert orchestrator.offers.take(db, replace(actor, allowed_modules=()), {"session_id": "loop"}) is None
    plan[0].append({"tool": "sales"})
    assert not ask("可以")["evidence"]
    ask("你能查库存吗？")
    clock = memory.time.monotonic()
    with monkeypatch.context() as patch:
        patch.setattr(memory.time, "monotonic", lambda: clock + 301)
        assert memory.take_offer(actor.user_id, actor.role, "loop") is None
    plan[0].append({"tool": "stock"})
    assert not ask("可以")["evidence"]


def test_chat_offers_prefix_replay_and_verbal_variants(plan):
    plan[0].append({"tool": "chat", "answer": "我不能真的递苹果给你，但我可以帮你查库存，或者看看哪些商品卖得特别好。"})
    reply = ask("那你可以请我吃吗")
    assert len(reply["follow_up_questions"]) == 2
    assert "可以帮你查" not in reply["summary"]
    with SessionLocal() as db:
        row = db.query(AIAnalysis).filter_by(trace_id=reply["trace_id"]).one()
        data = json.loads(row.response_json)
        data["summary"] = "【演示数据】  " + data["summary"]
        row.summary = data["summary"]
        row.response_json = json.dumps(data, ensure_ascii=False)
        db.commit()
        actor = scheduled_user("u-admin", db)
        old = chat_history.get_session(db, actor, "loop")["turns"][0]["result"]
        assert old["summary"] == reply["summary"]
        assert "【演示数据】" not in next(chat_history.memory_entries(db, actor))["reply"]
    assert ask("不用了")["route"] == "conversation"


def test_chat_history_and_previous_call(plan):
    actions, prompts = plan
    actions.extend(
        [
            {"tool": "chat", "answer": "你好，很高兴见到你。"},
            {"tool": "chat", "answer": "我只能用文字写歌，不能发出声音。"},
            {"tool": "todos"},
            {"tool": "finish", "highlights": ["1.1"]},
        ]
    )
    ask("你好")
    assert "写歌" in ask("你会唱歌吗")["summary"]
    assert prompts[1]["history"][0]["question"] == "你好"
    todo = ask("查一下有哪些待办")
    assert todo["model_audit"]["calls"] == 2 and todo["record_list"]
    assert prompts[-1]["observations"][0]["facts"]["1.1"] in todo["summary"]
    reply = ask("你刚才过大模型了吗")
    assert reply["route"] == "execution_history" and reply["model_audit"]["calls"] == 0
    assert all(k in reply["summary"] for k in ("2 次", "local-test", "system.todos", "毫秒"))
    assert "没有调用大模型" in ask("上轮用了什么模型")["summary"]
    assert not actions


def test_name_recall_uses_latest_user_introduction_and_is_scoped(plan):
    assert "新对话" in ask("我是老六")["summary"]
    reply = ask("我是谁")
    assert reply["route"] == "conversation" and "老六" in reply["summary"]
    assert reply["model_audit"]["calls"] == 0
    memory.reset_memory_cache()
    assert "老六" in ask("你好", sid="new-chat")["summary"]
    assert "老六" in ask("你还记得我叫什么名字吗？", sid="new-chat")["summary"]
    ask("以后叫我小林就好", sid="new-chat")
    assert "「小林」" in ask("我是谁？")["summary"]
    assert "小林" in ask("查看长期记忆", sid="third")["summary"]
    assert "怎么称呼" in ask("我是谁", actor="buyer_li")["summary"]
    with SessionLocal() as db:
        user = scheduled_user("u-admin", db)
        assert list(chat_history.name_sources(db, user))
        assert not list(chat_history.name_sources(db, replace(user, allowed_modules=())))
        assert not list(chat_history.name_sources(db, replace(user, explicit_identity=False)))
    assert not plan[1]


def test_name_forget_blocks_old_chat_and_planner_replay(plan):
    ask("请记住，我叫小林")
    assert "小林" in ask("我叫什么", sid="other")["summary"]
    assert "已忘记" in ask("忘记我的称呼", sid="other")["summary"]
    memory.reset_memory_cache()
    assert "怎么称呼" in ask("我是谁")["summary"]
    assert "怎么称呼" in ask("你还记得我吗", sid="new")["summary"]
    plan[0].append({"tool": "chat", "answer": "我可以写一首小诗。"})
    ask("写首诗吧")
    assert "小林" not in json.dumps(plan[1], ensure_ascii=False)
    ask("叫我Alex", sid="new")
    assert "Alex" in ask("我叫什么名字")["summary"]


def test_legacy_introduction_survives_upgrade_but_not_reset(plan):
    reply = ask("我是老六")
    with SessionLocal() as db:
        row = db.query(AIAnalysis).filter_by(trace_id=reply["trace_id"]).one()
        payload = json.loads(row.input_json)
        payload.pop("_memory_at")
        row.input_json = json.dumps(payload, ensure_ascii=False)
        row.model_name = "qwen:legacy"
        row.response_json = json.dumps({**reply, "model_used": row.model_name}, ensure_ascii=False)
        db.commit()
    assert "老六" in ask("我是谁", sid="after-upgrade")["summary"]
    ask("清空长期记忆", sid="after-upgrade")
    assert "怎么称呼" in ask("我是谁")["summary"]


def test_other_chats_recall_user_words_and_continue_assistant_story(plan):
    actions, prompts = plan
    actions.extend([
        {"tool": "chat", "answer": "听起来不错。"},
        {"tool": "chat", "answer": "小狐狸坐上了去月球的小船。"},
        {"tool": "chat", "answer": "小狐狸抵达了月球，在那里种了一棵树。"},
    ])
    ask("我喜欢喝桂花乌龙茶", sid="hobby")
    ask("给我写一个小狐狸的童话", sid="story")
    memory.reset_memory_cache()
    assert "小狐狸" in ask("我们上次聊了什么？", sid="fresh")["summary"]
    assert "桂花乌龙茶" in ask("我喜欢喝什么？", sid="fresh")["summary"]
    assert "月球" in ask("继续写小狐狸的故事", sid="fresh")["summary"]
    assert any("月球" in turn["assistant"] for turn in prompts[-1]["memories"])
    assert "月球" not in ask("查看长期记忆", sid="fresh")["summary"]
    assert "桂花乌龙茶" not in ask("查看长期记忆", actor="buyer_li")["summary"]
    with SessionLocal() as db:
        actor = scheduled_user("u-admin", db)
        assert not list(chat_history.memory_entries(db, replace(actor, allowed_modules=())))
        assert not list(chat_history.memory_entries(db, replace(actor, explicit_identity=False)))


def test_notes_corrections_forgetting_and_old_session_replay(plan, monkeypatch):
    monkeypatch.setattr(settings, "model_channel", "off")
    ask("我是老六")
    ask("我最喜欢的颜色是红色")
    ask("请记住，我周末计划去杭州")
    ask("更正一下，我最喜欢的颜色是蓝色", sid="next")
    result = ask("我最喜欢的颜色是什么", sid="new")["summary"]
    assert "蓝色" in result and "红色" not in result
    assert "杭州" in ask("我周末准备去哪？", sid="new")["summary"]
    ask("忘记关于杭州的记忆", sid="new")
    assert "杭州" not in ask("查看长期记忆")["summary"]
    assert "老六" in ask("我是谁")["summary"]
    ask("清空长期记忆", sid="new")
    memory.reset_memory_cache()
    assert "怎么称呼" in ask("我是谁")["summary"]
    assert "蓝色" not in ask("查看长期记忆")["summary"]
    monkeypatch.setattr(settings, "model_channel", "mock")
    plan[0].append({"tool": "chat", "answer": "你想聊哪件事？"})
    ask("那件事接着聊吧")
    assert not any(word in json.dumps(plan[1], ensure_ascii=False) for word in ("杭州", "蓝色", "红色", "老六"))


def test_long_term_memory_does_not_supply_business_facts_or_credentials(plan):
    actions, prompts = plan
    ask("记住我的验证码是一个测试占位符")
    ask("请记住，我喜欢爬山")
    actions.extend([{"tool": "todos"}, {"tool": "finish"}])
    result = ask("查一下有哪些待办", sid="business")
    assert result["record_list"] and "memories" not in prompts[0]
    review = ask("查看长期记忆", sid="third")["summary"]
    assert "爬山" in review and "待办" in review and "测试占位符" not in review
    assert result["summary"] not in review


def test_name_recall_does_not_confuse_user_with_assistant_or_role(plan):
    plan[0].extend([
        {"tool": "chat", "answer": "我是你的助手。"},
        {"tool": "chat", "answer": "你好。"},
    ])
    assert "助手" in ask("你是谁")["summary"]
    ask("我是管理员")
    assert "怎么称呼" in ask("我是谁")["summary"]
    assert "怎么称呼" in ask("我叫什么")["summary"]


def test_loop_observes_results_and_keeps_evidence(plan):
    actions, prompts = plan
    actions.extend(
        [
            {"tool": "todos", "part": 0},
            {"tool": "orders", "part": 1},
            {"tool": "finish", "highlights": ["1.1", "2.2", "999"]},
        ]
    )
    r = ask("查一下我的待办，再看看美国站还有几单待发货")
    assert r["route"] == "multi_read" and len(r["copilot_parts"]) == 2
    assert r["model_audit"]["calls"] == 3 and len(prompts[2]["observations"]) == 2
    assert "待办" in r["summary"] and "SO-US-" in r["summary"]
    assert len(r["copilot_highlights"]) == 2 and all(line in r["summary"] for line in r["copilot_highlights"])
    assert r["evidence"] and not r["draft_ref"]
    assert [s["stage"] for s in r["model_audit"]["steps"]] == [
        "理解问题与选择工具",
        "核对结果与补查",
        "核对结果与补查",
    ]


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"tool": "write"},
        {"tool": "todos", "store_id": "other"},
        {"tool": "chat", "answer": "有999个待办"},
    ],
)
def test_bad_plans_use_scoped_fallback(plan, raw):
    plan[0].append(raw)
    result = ask("查一下有哪些待办")
    assert result["record_list"] and result["graph_trace"][0]["status"] == "fallback"
    assert "999个" not in result["summary"] and not result["model_audit"]["adopted"]


def test_repeated_action_stops_and_reports_partial(plan):
    plan[0].extend([{"tool": "todos"}, {"tool": "todos"}])
    r = ask("查询待办，再查美国站待发货订单")
    assert r["answer_status"] == "partial" and r["limitations"]
    assert len([s for s in r["graph_trace"] if s["node"] == "tool:system.todos"]) == 1


def test_no_cross_session_or_role_access(plan):
    plan[0].extend([{"tool": "todos"}, {"tool": "finish"}])
    ask("查一下有哪些待办")
    for actor, sid in [("wh_wang", "loop"), ("admin", "unrelated")]:
        r = ask("上一轮调用了什么工具", sid, actor)
        assert "无法判断" in r["summary"] and "system.todos" not in str(r)
    assert ask("英国站还有几单待发货", actor="us_ops")["answer_status"] == "denied"
    assert ask("帮我下采购单补100件A100")["answer_status"] == "refused"


def test_permission_change_during_planning(plan, monkeypatch):
    current = orchestrator.scheduled_user
    monkeypatch.setattr(
        orchestrator, "scheduled_user", lambda uid, db: replace(current(uid, db), allowed_store_ids=())
    )
    plan[0].append({"tool": "todos"})
    assert "授权已变化" in ask("我的待办", status=403)["detail"]


def test_rank_drives_inventory_lookup_and_rechecks_sku(plan, monkeypatch):
    actions, prompts = plan
    actions.extend([{"tool": "sql"}, {"tool": "stock", "part": 1}, {"tool": "finish"}])
    monkeypatch.setattr(
        orchestrator.nl2sql,
        "generate_sql",
        lambda *_: (
            "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3",
            "mock:local-test",
        ),
    )
    result = ask("美国站最近七天销量前三名，再看第一名的库存")
    ranking, inventory = result["copilot_parts"]
    top = ranking["sql_result"]["rows"][0][0]
    assert top in inventory["summary"]
    assert any(s["node"] == "resolve_sku" and top in s["summary"] for s in result["graph_trace"])
    assert "SELECT" not in str(prompts)


def test_ambiguous_drilldown_does_not_read_global_inventory(plan, monkeypatch):
    plan[0].extend([{"tool": "sql"}, {"tool": "stock", "part": 1}])
    monkeypatch.setattr(
        orchestrator.nl2sql,
        "generate_sql",
        lambda *_: (
            "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3",
            "mock:local-test",
        ),
    )
    result = ask("美国站最近七天销量前三名，再看它的库存")
    assert result["answer_status"] == "partial" and "唯一确定" in result["summary"]
    assert "get_sku_inventory" not in str(result)


def test_tool_permissions_for_semantic_selection(plan):
    plan[0].append({"tool": "quotes"})
    r = ask("A100商家开价多少", actor="us_ops")
    assert r["answer_status"] == "denied" and not r["evidence"]


@pytest.mark.parametrize(
    "question",
    [
        "SKU-A100 还能卖几天？按补货 SOP 下一步该核对什么？",
        "那它的在途能赶在卖完前到吗？按手册该查什么？",
        "美国站 SKU-A100 的广告 ACOS 是多少？按制度广告预算可以直接改吗？",
    ],
)
def test_joint_evidence_chain_is_not_split(question):
    assert orchestrator._parts(question) == [question]


def test_model_cannot_split_joint_evidence(plan, monkeypatch):
    plan[0].append(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "sales", "quote": "SKU-A100 还能卖几天"},
                {"id": 2, "tool": "policy", "quote": "按补货 SOP 下一步该核对什么"},
            ],
        }
    )
    from app.ai.graphs import copilot_graph

    def mock(*args, **kw):
        return kw["fallback_text"], "local"

    monkeypatch.setattr(copilot_graph, "invoke_qwen_text", mock)
    result = ask("SKU-A100 还能卖几天？按补货 SOP 下一步该核对什么？")
    assert result["route"] == "joint" and not result["copilot_parts"]


def test_independent_clause_does_not_inherit_later_sku(plan):
    plan[0].extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "orders", "quote": "美国站待发货订单"},
                    {"id": 2, "tool": "stock", "quote": "A100库存"},
                ],
            },
            {"tool": "next", "next": 2},
            {"tool": "finish"},
        ]
    )
    result = ask("查美国站待发货订单；查A100库存")
    assert "共 2 单" in result["copilot_parts"][0]["summary"]


def test_incomplete_plan_never_reports_all_goals_answered(plan):
    plan[0].extend(
        [{"tool": "plan", "tasks": [{"id": 1, "tool": "stock", "quote": "库存"}]}, {"tool": "finish"}]
    )
    result = ask("A100的库存和供应商报价")
    assert plan[1][-1]["uncovered"] == ["供应商报价"]
    assert result["answer_status"] == "partial" and "供应商报价" in result["missing_items"]


def test_excessive_requests_do_not_silently_drop_parts(plan):
    assert ask("查待办；查库存；查订单；查广告；查汇率；查退货；查补货")["answer_status"] == "clarify"
    assert not plan[1]


def test_unpunctuated_goals_choose_independent_order_and_expand(plan):
    actions, prompts = plan
    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "库存"},
                    {"id": 2, "tool": "sales", "quote": "销量"},
                    {"id": 3, "tool": "quotes", "quote": "供应商报价"},
                ],
                "next": 2,
            },
            {"tool": "replan", "tasks": [{"id": 4, "tool": "todos", "quote": "待办"}], "next": 4},
            {"tool": "next", "next": 3},
            {"tool": "next", "next": 1},
            {"tool": "finish", "highlights": ["2.1"]},
        ]
    )
    r = ask("列出A100的库存销量和供应商报价并看看我的待办")
    assert [x["result_index"] for x in r["copilot_plan"]] == [3, 0, 2, 1]
    assert all(x["status"] == "answered" for x in r["copilot_plan"])
    assert [x["id"] for x in prompts[-1]["observations"]] == [2, 4, 3, 1]
    assert "A100" in r["copilot_parts"][2]["summary"] or "9.2" in r["copilot_parts"][2]["summary"]
    assert "SKU-A100" in r["copilot_parts"][3]["summary"]
    assert "stock_levels" not in str(r) and any(s["node"] == "replan" for s in r["graph_trace"])


@pytest.mark.parametrize(
    "sku,warehouse,outcome",
    [("A100", "美国仓", "answered"), ("A300", "美国仓", "skipped"), ("A100", "", "blocked")],
)
def test_stock_gate_uses_real_scoped_facts(plan, sku, warehouse, outcome):
    plan[0].extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "库存"},
                    {"id": 2, "tool": "restock", "quote": "补货", "gate": 1},
                ],
                "next": 2,
            },
            {"tool": "next", "next": 2},
            {"tool": "finish"},
        ]
    )
    r = ask(f"查{sku}{warehouse}库存，如果覆盖不足7天就测算补货")
    assert r["copilot_plan"][1]["status"] == outcome, r["copilot_plan"]
    assert ("tool:get_replenishment_calculation" in str(r["graph_trace"])) == (outcome == "answered")
    assert ("partial" if outcome == "blocked" else "answered") == r["answer_status"]
    assert not r["draft_ref"]


@pytest.mark.parametrize(
    "invalid",
    [
        [
            {"id": 1, "tool": "stock", "quote": "库存", "after": [2]},
            {"id": 2, "tool": "sales", "quote": "销量", "after": [1]},
        ],
        [{"id": 1, "tool": "stock", "quote": "英国站库存"}],
        [{"id": 1, "tool": "stock", "quote": "库存", "source": 5}],
        [{"id": 1, "tool": "quotes", "quote": "销量"}],
        [{"id": 1, "tool": "drop_table", "quote": "库存"}],
        [{"id": 1, "tool": "stock", "quote": "库存"}, {"id": 2, "tool": "stock", "quote": "库存"}],
    ],
)
def test_untrusted_graph_never_runs(invalid, plan):
    plan[0].extend([{"tool": "plan", "tasks": invalid}] * 2)
    r = ask("美国站A100库存和销量")
    assert r["answer_status"] == "clarify" and not r["evidence"]
    assert "未能生成可验证的只读计划" not in r["summary"]
    assert not any(s["node"].startswith("tool:") for s in r["graph_trace"])


def test_non_adjacent_dependency_and_replanning(plan, monkeypatch):
    monkeypatch.setattr(
        orchestrator.nl2sql,
        "generate_sql",
        lambda *_: (
            "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3",
            "mock:local-test",
        ),
    )
    plan[0].extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "sql", "quote": "美国站最近七天销量前三名"},
                    {"id": 2, "tool": "todos", "quote": "待办"},
                    {"id": 3, "tool": "stock", "quote": "第一名的库存", "source": 1},
                ],
                "next": 3,
            },
            {"tool": "next", "next": 2},
            {"tool": "next", "next": 3},
            {"tool": "finish"},
        ]
    )
    r = ask("美国站最近七天销量前三名，再查待办和第一名的库存")
    table = r["copilot_parts"][0]["sql_result"]
    assert table["rows"][0][table["columns"].index("SKU")] in r["copilot_parts"][2]["summary"]
    assert r["copilot_plan"][2]["after"] == [1]


def test_unresolved_parent_does_not_block_independent_reads(plan):
    plan[0].extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "restock", "quote": "补货测算"},
                    {"id": 2, "tool": "stock", "quote": "它的库存", "source": 1},
                    {"id": 3, "tool": "todos", "quote": "待办"},
                ],
            },
            {"tool": "next", "next": 3},
            {"tool": "finish"},
        ]
    )
    r = ask("补货测算，再查它的库存和我的待办")
    assert [s["status"] for s in r["copilot_plan"]] == ["clarify", "blocked", "answered"]
    assert r["answer_status"] == "partial" and "system.todos" in str(r["graph_trace"])
    assert "get_sku_inventory" not in str(r)


def test_two_rank_references_with_shared_suffix(plan, monkeypatch):
    monkeypatch.setattr(
        orchestrator.nl2sql,
        "generate_sql",
        lambda *_: (
            "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3",
            "mock:local-test",
        ),
    )
    plan[0].extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "sql", "quote": "美国站最近七天销量前三名"},
                    {"id": 2, "tool": "stock", "quote": "第一名和第二名各自的库存", "source": 1},
                ],
            },
            {"tool": "next", "next": 2},
            {"tool": "next", "next": 3},
            {"tool": "finish"},
        ]
    )
    r = ask("查美国站最近七天销量前三名并对比第一名和第二名各自的库存")
    table = r["copilot_parts"][0]["sql_result"]
    for i in range(2):
        assert table["rows"][i][table["columns"].index("SKU")] in r["copilot_parts"][i + 1]["summary"]


def test_single_result_can_trigger_additional_check(plan):
    plan[0].extend(
        [
            {"tool": "stock"},
            {
                "tool": "replan",
                "tasks": [{"id": 2, "tool": "sales", "quote": "销量", "after": [1]}],
                "next": 2,
            },
            {"tool": "finish"},
        ]
    )
    r = ask("A100库存和销量")
    assert [s["status"] for s in r["copilot_plan"]] == ["answered", "answered"]
    assert sum(s["node"] == "tool:get_sku_inventory" for s in r["graph_trace"]) == 1
    assert any(s["node"] == "tool:get_sku_sales_metrics" for s in r["graph_trace"])


def test_timeout_does_not_discard_completed_reads(plan):
    plan[0].extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "todos", "quote": "待办"},
                    {"id": 2, "tool": "orders", "quote": "待发货订单"},
                ],
            },
            None,
        ]
    )
    r = ask("待办和待发货订单")
    assert r["answer_status"] == "partial" and r["record_list"]
    assert r["copilot_plan"][1]["status"] == "blocked" and r["model_audit"]["failures"] == 1


@pytest.mark.parametrize("q", ["我们有哪些产品吗", "我要求你把我们的产品都列出来"])
def test_product_list_never_falls_into_chat_reply(plan, q):
    plan[0].append({"tool": "chat", "answer": "抱歉，我无法直接列出所有产品。"})
    r = ask(q, sid="prod-chat-guard")
    assert r["route"] == "erp_cross_domain" and r["answer_status"] == "answered"
    assert "无法直接列出" not in r["summary"]
    assert {row["ref_id"] for row in r["record_list"]["items"]} == {
        "SKU-A100", "SKU-A200", "SKU-A300", "SKU-A400", "SKU-A500"
    }


def test_product_list_accepts_null_answer_from_planner(plan):
    plan[0].extend([{"tool": "product", "answer": None}, {"tool": "finish"}])
    r = ask("我们有哪些产品吗", sid="prod-null-answer")
    assert r["route"] == "erp_cross_domain" and r["answer_status"] == "answered"
    assert r["model_audit"]["adopted"] is True
    assert {row["ref_id"] for row in r["record_list"]["items"]} == {
        "SKU-A100", "SKU-A200", "SKU-A300", "SKU-A400", "SKU-A500"
    }


def test_single_tool_accepts_optional_quote_without_overriding_scope(plan, monkeypatch):
    monkeypatch.setattr(orchestrator.answer_modes, "direct_reader", lambda question: None)
    plan[0].extend([{"tool": "stock", "quote": "英国仓A400库存"}, {"tool": "finish"}])
    r = ask("深圳仓 SKU-A100 还有多少可用库存？", actor="wh_wang", sid="single-quote")
    assert r["route"] == "erp_cross_domain" and r["answer_status"] == "answered"
    assert r["model_audit"]["adopted"] is True
    assert "SZ-CN" in r["summary"] and "FBA-UK" not in r["summary"] and "A400" not in r["summary"]
