import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI

from app.ai import llm, streaming
from app.ai.registry import agent_registry
from app.ai.schemas import AIScenarioResponse
from app.main import app

ADMIN = {"X-Demo-User": "u-admin", "Accept": streaming.MEDIA_TYPE}


@pytest.fixture
def client(fresh_demo_db):
    with TestClient(app) as c:
        yield c


def read(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(streaming.MEDIA_TYPE)
    events = [json.loads(line) for line in response.iter_lines()]
    assert events[0]["type"] == "status"
    assert [e["type"] for e in events if e["type"] in ("result", "error")] == [events[-1]["type"]]
    return events


def test_stream_and_json_share_one_history_entry_per_run(client):
    body = {"question": "SKU-A100 还有多少库存？", "session_id": "stream-chat"}
    events = read(client.post("/api/ai/chat", headers=ADMIN, json=body))
    result = events[-1]["data"]
    assert result["trace_id"] and result["demo"] and "stock_levels" not in result
    assert "".join(e["data"] for e in events if e["type"] == "delta") == result["summary"]
    plain = client.post("/api/ai/chat", headers={"X-Demo-User": "u-admin"}, json=body).json()
    assert plain["summary"] == result["summary"]
    history = client.get("/api/ai/chat/sessions/stream-chat", headers=ADMIN).json()
    assert [turn["result"]["trace_id"] for turn in history["turns"]] == [result["trace_id"], plain["trace_id"]]


def test_stream_preflight_and_late_errors(client, monkeypatch):
    response = client.post("/api/ai/replenishment/v2", headers={**ADMIN, "X-Demo-User": "u-warehouse"},
                           json={"sku_code": "SKU-A100", "mode": "diagnose"})
    assert response.status_code == 403
    assert client.post("/api/ai/scenarios/profit_attribution", headers=ADMIN, json={"bad": 1}).status_code == 422

    def fail(**kwargs):
        raise PermissionError("无权访问")

    monkeypatch.setattr(agent_registry.get("inventory_health"), "handler", fail)
    events = read(client.post("/api/ai/scenarios/inventory_health", headers=ADMIN, json={}))
    assert events[-1] == {"type": "error", "data": {"status": 403, "detail": "无权访问"}}
    assert all(e["type"] != "delta" for e in events)


@pytest.mark.parametrize("interrupted", [True, False])
def test_public_text_stream_meter_and_fallback(client, monkeypatch, interrupted):
    def chunks(self, messages, **kwargs):
        assert kwargs["stream_usage"]
        yield ChatGenerationChunk(message=AIMessageChunk(content="演示"))
        if interrupted:
            raise RuntimeError("private error")
        yield ChatGenerationChunk(message=AIMessageChunk(content="数据"))

    def answer(**kwargs):
        text, model = llm.invoke_qwen_text("test", "test", fallback_text="规则结果", public_answer=True)
        return AIScenarioResponse(scenario="global_copilot", agent_id="Agent 10", owner="core",
                                  summary=text, model_used=model, data_as_of="2026-12-11")

    monkeypatch.setattr(ChatOpenAI, "_stream", chunks)
    monkeypatch.setattr(llm, "get_qwen_chat_model", lambda **kw: llm.MeteredChat(model="test", api_key="local"))
    monkeypatch.setattr(agent_registry.get("global_copilot"), "handler", answer)
    events = read(client.post("/api/ai/chat", headers=ADMIN, json={"question": "你好"}))
    result = events[-1]["data"]
    assert result["model_audit"]["calls"] == 1
    assert result["model_audit"]["failures"] == int(interrupted)
    deltas = [e["data"] for e in events if e["type"] == "delta"]
    assert deltas[0] == "演示"
    if interrupted:
        assert any(e["type"] == "reset" for e in events)
        assert result["summary"].startswith("规则结果") and "private error" not in str(events)
    else:
        assert deltas == ["演示", "数据"]
        assert result["summary"] == "演示数据"
