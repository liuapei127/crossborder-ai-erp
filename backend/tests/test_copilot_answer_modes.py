"""Agent 10 routing contracts. All model responses are stubbed locally."""
import json

import pytest
from fastapi.testclient import TestClient

from app.ai import meter
from app.ai.copilot import answer_modes, case_advice, nl2sql, orchestrator
from app.core.config import settings
from app.main import app


@pytest.fixture
def chat(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    monkeypatch.setattr(settings, "model_channel", "mock")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:1/v1")
    client = TestClient(app)

    def unexpected(*args, **kwargs):
        pytest.fail("The general planner should not run for these requests")

    monkeypatch.setattr(orchestrator, "invoke_qwen_text", unexpected)

    def ask(q, actor="admin"):
        response = client.post("/api/ai/chat", json={"question": q}, headers={"X-Demo-User": actor})
        assert response.status_code == 200, response.text[:180]
        data = response.json()
        assert data["draft_ref"] is None
        return data

    return ask


def model(output, seen):
    def invoke(system, prompt, **kwargs):
        seen.append(prompt)
        request = meter.active.get()
        request.record(request.reserve(), "stub", 0, 1, "ok")
        return output, "mock:stub"
    return invoke


def test_exact_and_aggregate(chat, monkeypatch):
    stock = chat("SKU-A100 美西仓还有多少可用库存？")
    assert stock["answer_mode"] == "direct" and stock["model_audit"]["calls"] == 0
    assert "18" in stock["summary"]
    assert answer_modes.direct_reader("SKU-A100 库存是多少，应该加投吗？") is None
    assert not answer_modes.single_aggregate("美国站近7天销量前3名，再看第一名库存")
    seen = []
    monkeypatch.setattr(nl2sql, "invoke_qwen_text", model(
        "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3", seen
    ))
    stats = chat("美国站近7天按 SKU 汇总销量，降序取前3名")
    assert stats["answer_mode"] == "query" and stats["sql_result"]
    assert stats["model_audit"]["calls"] == 1


def test_grounded_advice_and_permissions(chat, monkeypatch):
    seen = []
    advice = dict(refs=[1, 2, 3], reason="库存覆盖有限，建议暂缓加投。", next_step="先核实上架时间。")
    monkeypatch.setattr(answer_modes, "invoke_qwen_text", model(json.dumps(advice), seen))
    question = "SKU-A100 现在适合提高广告预算吗？"
    result = chat(question)
    assert result["answer_mode"] == "decision" and result["model_audit"]["adopted"]
    assert "暂缓加投" in result["summary"] and "ACOS" in result["summary"]
    assert {"投放表现", "贡献利润", "补货约束"} <= {e["metric"] for e in result["evidence"]}
    assert "ACOS" in seen[0] and "上期" in seen[0] and "可售" in seen[0]
    assert chat(question, "wh_wang")["answer_status"] == "denied"
    assert len(seen) == 1


@pytest.mark.parametrize("refs,reason", [([99], "暂缓增加预算"), ([1], "已调整预算"), ([1], "预测增长 500%")])
def test_reject_ungrounded_advice(chat, monkeypatch, refs, reason):
    data = dict(refs=refs, reason=reason, next_step="等待下一批入库")
    monkeypatch.setattr(answer_modes, "invoke_qwen_text", model(json.dumps(data), []))
    response = chat("SKU-A100 现在适合提高广告预算吗？")
    assert not response["model_audit"]["adopted"]
    assert "未通过校验" in response["summary"] and "ACOS" in response["summary"]


def test_consultation_and_hypothetical(chat, monkeypatch):
    seen = []
    monkeypatch.setattr(case_advice, "invoke_qwen_text", model(
        json.dumps(dict(answer="先核对上架状态与订单同步，再检查流量。", steps=[])), seen
    ))
    result = chat("某款商品连续三天零销量，怎么区分没需求、缺货和订单数据没同步？")
    assert result["answer_mode"] == "knowledge" and not result["evidence"]
    assert list(json.loads(seen[0])) == ["question"]
    monkeypatch.setattr(answer_modes, "invoke_qwen_text", model(
        json.dumps(dict(refs=[1], reason="优先保紧急缺口。", next_step="补齐单价与在途明细。")), seen
    ))
    case = chat("采购预算只有2000美元，三款商品合计需要3200美元。你会用哪些数据决定先补谁、各补多少？")
    assert case["answer_mode"] == "decision" and "1200" in case["summary"]
    assert "未查业务记录" in json.loads(seen[-1])["source"]


@pytest.mark.parametrize("text", [
    "已逾期三天，再拖一天将影响交付。",
    "当前覆盖不足七天，需核实在途。",
    "不能据此认定值得拆单或直接下单。",
    "仅作试算，不宣称已分配或已采购。",
    "先复核后提报，不直接执行。",
    "需核实交期。" * 33,
])
def test_grounded_durations_warnings_and_length(text):
    raw = json.dumps(dict(refs=[1], reason=text, next_step="请复核到货计划。" * 18))
    answer_modes._parse(raw, 1, 1, facts=["已逾期 3 天。再拖一天可能延误。"], constraints=["按库存覆盖不足七天筛查。"])


@pytest.mark.parametrize("text", [
    "已逾期三天，需核实。", "再拖一百天将影响交付。", "建议直接下单。", "已执行采购。",
    "不直接执行。立即付款。", "建议立即采购。", "直接调整预算。", "不直接执行，但已派单。",
    "不宣称已分配，已采购。", "已经采购并提交。",
    "请复核金额。" * 41, "预计利润上涨20%。", "库存覆盖不足七天。",
])
def test_unsupported_claims_still_rejected(text):
    raw = json.dumps(dict(refs=[1], reason=text, next_step="请复核到货计划。"))
    with pytest.raises(ValueError):
        answer_modes._parse(raw, 2, 1, facts=["已逾期 2 天", "已逾期 3 天"])


def test_retry_with_bounded_validation_feedback(chat, monkeypatch):
    prompts = []
    def invoke(system, prompt, **kw):
        assert kw["json_object"]
        prompts.append((system, prompt))
        answer = dict(refs=[1], reason="短期暂缓加投。", next_step="核实上架时间。")
        if len(prompts) == 1:
            answer["reason"] = "错误内容" * 62
        return model(json.dumps(answer), [])(system, prompt)
    monkeypatch.setattr(answer_modes, "invoke_qwen_text", invoke)
    result = chat("SKU-A100 现在适合提高广告预算吗？")
    assert len(prompts) == 2 and prompts[0][1] == prompts[1][1]
    assert "长度 248" in prompts[1][0] and "错误内容" not in prompts[1][0]
    assert [s["validation"]["code"] for s in result["model_audit"]["steps"]] == ["invalid_fields", "ok"]
    assert "错误内容" not in str(result) and result["model_audit"]["adopted"]


def test_json_retry_never_repairs_untrusted_quotes_in_place(chat, monkeypatch):
    prompts = []
    def invoke(system, prompt, **kw):
        assert kw["json_object"]
        prompts.append(system)
        raw = ('{"steps":[],"answer":"需核实"未交"数量"}' if len(prompts) == 1
               else '{"steps":[],"answer":"先核实未交数量与预付款，重算补货缺口。"}')
        return model(raw, [])(system, prompt)
    monkeypatch.setattr(case_advice, "invoke_qwen_text", invoke)
    result = chat("供应商确认剩下 20 件不再交付。关闭采购单前，要怎样处理未交数量、预付款和补货缺口？")
    assert "英文双引号" in prompts[1] and "上次输出未通过校验" in prompts[1]
    assert [s["validation"]["code"] for s in result["model_audit"]["steps"]] == ["invalid_json", "ok"]
    assert result["answer_status"] == "answered"


def test_account_restriction_is_not_a_validation_error(chat, monkeypatch):
    from app.ai.llm import _provider_error

    class Denied(Exception):
        status_code = 400
        code = "Arrearage"

    def blocked(*args, **kwargs):
        req = meter.active.get()
        req.record(req.reserve(), "stub", 0, 1, _provider_error(Denied()))
        return "", "deterministic-fallback"

    monkeypatch.setattr(case_advice, "invoke_qwen_text", blocked)
    monkeypatch.setattr(answer_modes, "invoke_qwen_text", blocked)
    for question in ("SKU-A100 现在适合提高广告预算吗？",
                     "供应商确认剩下 20 件不再交付。关闭采购单前，要怎样处理未交数量、预付款和补货缺口？"):
        result = chat(question)
        assert "账户受限" in result["summary"]
        assert result["model_audit"]["calls"] == result["model_audit"]["failures"] == 1
        assert result["model_audit"]["steps"][0]["state"] == "account_overdue"


def test_split_order_compares_both_supplier_lead_times(chat, monkeypatch):
    example = dict(refs=[1], reason="快供到货及时，理论上无断货缺口。", next_step="核实日销与单件贡献。")
    seen = []
    def respond(system, prompt, **kw):
        if seen:
            assert "慢供" in system and kw["fast"]
            example["reason"] = "慢供会断货，先比较拆单溢价与可挽回的贡献。"
        return model(json.dumps(example), seen)(system, prompt)
    monkeypatch.setattr(answer_modes, "invoke_qwen_text", respond)
    answer = chat("供应商甲单价 9 美元、交期 20 天，乙单价 10 美元、交期 8 天。现货只够 10 天，怎样判断是否值得拆单？")
    assert "仍有 10 天断货缺口" in answer["summary"] and "剩余断货缺口为 0 天" in answer["summary"]
    assert [s["validation"]["code"] for s in answer["model_audit"]["steps"]] == ["gap_conflict", "ok"]
