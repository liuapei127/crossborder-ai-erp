import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai import memory
from app.ai.copilot import facts
from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AIAnalysis

ADMIN = {"X-Demo-User": "u-admin"}
WAREHOUSE = {"X-Demo-User": "u-warehouse"}


@pytest.fixture
def client(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "dashscope_api_key", "")
    monkeypatch.setattr(settings, "redis_url", "")
    memory.reset_memory_cache()
    with TestClient(app) as c:
        yield c
    memory.reset_memory_cache()


def chat(client, headers, question, session_id):
    response = client.post("/api/ai/chat", headers=headers,
                           json={"question": question, "session_id": session_id})
    assert response.status_code == 200
    return response.json()


def test_copilot_history_lists_and_restores_sessions(client):
    first = chat(client, ADMIN, "查询英国站 SKU-A400 的库存和利润", "history-a")
    chat(client, ADMIN, "那它还能卖几天？", "history-a")
    second = chat(client, ADMIN, "FNSKU 和 MSKU 的区别是什么？", "history-b")
    chat(client, WAREHOUSE, "深圳仓 SKU-A100 还有多少可用库存？", "history-owner")

    listing = client.get("/api/ai/chat/sessions", headers=ADMIN)
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert {item["session_id"] for item in items} == {"history-b", "history-a"}
    by_id = {item["session_id"]: item for item in items}
    assert by_id["history-a"]["turn_count"] == 2
    assert by_id["history-a"]["title"] == "查询英国站 SKU-A400 的库存和利润"
    assert by_id["history-b"]["title"] == "FNSKU 和 MSKU 的区别是什么？"
    assert by_id["history-b"]["updated_at"]

    detail = client.get("/api/ai/chat/sessions/history-a", headers=ADMIN).json()
    assert detail["turn_count"] == 2
    assert [turn["question"] for turn in detail["turns"]] == [
        "查询英国站 SKU-A400 的库存和利润", "那它还能卖几天？"]
    assert detail["turns"][0]["result"]["trace_id"] == first["trace_id"]
    assert detail["turns"][0]["result"]["evidence"]
    assert second["trace_id"] not in str(detail)

    # Every user sees only their own conversations; another user cannot read it.
    assert client.get("/api/ai/chat/sessions", headers=WAREHOUSE).json()["items"][0]["session_id"] == "history-owner"
    assert client.get("/api/ai/chat/sessions/history-owner", headers=ADMIN).status_code == 404
    assert client.get("/api/ai/chat/sessions/history-a", headers=WAREHOUSE).status_code == 404

    # History is persistent after the short-term memory cache is cleared.
    memory.reset_memory_cache()
    assert len(client.get("/api/ai/chat/sessions", headers=ADMIN).json()["items"]) == 2
    cleared = client.delete("/api/ai/chat/session/history-a", headers=ADMIN)
    assert cleared.status_code == 200
    assert client.get("/api/ai/chat/sessions/history-a", headers=ADMIN).status_code == 200


def test_chat_audits_long_fallback_reason(client, monkeypatch):
    # Exercise the model fallback, even when a stock-only query has a local renderer.
    monkeypatch.setattr(facts, "bounded_summary", lambda *_: None)
    # A demo-only channel cannot run in the test environment.
    monkeypatch.setattr(settings, "model_channel", "bailian_demo")
    monkeypatch.setattr(settings, "llm_base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    chat(client, ADMIN, "为什么 SKU-A100 近期利润下降？", "fallback-history")
    result = chat(client, ADMIN, "那它的库存够卖几天？", "fallback-history")
    assert settings.channel_status in result["model_used"]
    with SessionLocal() as db:
        row = db.scalar(select(AIAnalysis).where(AIAnalysis.trace_id == result["trace_id"]))
        assert row.model_name == "deterministic-fallback"
        assert json.loads(row.response_json)["model_used"] == result["model_used"]


def test_copilot_history_filters_role_and_ignores_malformed_rows(client):
    chat(client, ADMIN, "FNSKU 和 MSKU 的区别是什么？", "role-history")
    with SessionLocal() as db:
        row = db.scalar(select(AIAnalysis).where(AIAnalysis.scenario == "global_copilot"))
        assert row is not None
        payload = json.loads(row.input_json)
        assert payload["_role"] == "admin" and payload["session_id"] == "role-history"
        payload["_role"] = "warehouse"
        row.input_json = json.dumps(payload, ensure_ascii=False)
        db.commit()

    assert client.get("/api/ai/chat/sessions", headers=ADMIN).json()["items"] == []
    assert client.get("/api/ai/chat/sessions/role-history", headers=ADMIN).status_code == 404
    assert client.get("/api/ai/chat/sessions/role-history", headers=WAREHOUSE).status_code == 404

    with SessionLocal() as db:
        db.add(AIAnalysis(
            id="aia-malformed-history", trace_id="tr-malformed-history", user_id="u-admin",
            scenario="global_copilot", input_json="{bad-json", summary="x", response_json="x",
            model_name="test", prompt_version="v1.3", latency_ms=0, status="success",
        ))
        db.commit()
    assert client.get("/api/ai/chat/sessions", headers=ADMIN).json()["items"] == []
