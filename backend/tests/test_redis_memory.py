from fastapi.testclient import TestClient
import pytest

from app.ai import memory
from app.ai.graphs import copilot_graph
from app.core.config import settings
from app.main import app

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


def test_redis_status_and_fallback(monkeypatch):
    memory.reset_memory_cache()
    monkeypatch.setattr(settings, "redis_url", "")
    assert memory.redis_status() == "memory"

    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    memory.reset_memory_cache()
    assert memory.redis_status() == "memory-fallback"

    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:6379/0")
    memory.reset_memory_cache()
    assert memory.redis_status() == "redis"


@pytest.mark.parametrize("url", ["", "redis://127.0.0.1:1/0", "redis://127.0.0.1:6379/0"])
def test_query_offer_one_shot_and_clear(monkeypatch, url):
    from uuid import uuid4

    monkeypatch.setattr(settings, "redis_url", url)
    session = ("u-admin", "admin", "test-" + uuid4().hex)
    memory.save_offer(*session, "first")
    assert memory.take_offer(*session) == "first"
    assert memory.take_offer(*session) is None
    memory.save_offer(*session, "next")
    memory.clear_session_history(*session)
    assert memory.take_offer(*session) is None


def test_health_exposes_redis_backend(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["redis_backend"] == "memory"
    assert res.json()["copilot_session_memory"] is True


def test_copilot_short_term_memory_and_role_isolation(client):
    r1 = client.post(
        "/api/ai/chat",
        headers=ADMIN,
        json={"question": "为什么 SKU-A100 近期利润下降？", "session_id": "sess-1"},
    )
    assert r1.status_code == 200
    assert r1.json()["success"] is True

    # Follow-up question without explicit SKU inherits SKU-A100 from short-term memory
    r2 = client.post(
        "/api/ai/chat",
        headers=ADMIN,
        json={"question": "那它的库存够卖几天？", "session_id": "sess-1"},
    )
    assert r2.status_code == 200
    trace_summaries = " ".join(step["summary"] for step in r2.json()["graph_trace"])
    assert "SKU-A100" in trace_summaries
    assert "继承短期记忆" in trace_summaries

    # Pure knowledge question in the same session still routes to knowledge_rag
    r3 = client.post(
        "/api/ai/chat",
        headers=ADMIN,
        json={"question": "FNSKU 和 MSKU 的区别是什么？", "session_id": "sess-1"},
    )
    assert r3.status_code == 200
    rag_trace = " ".join(step["summary"] for step in r3.json()["graph_trace"])
    assert "knowledge_rag" in rag_trace

    # Another user/role using the same session_id cannot inherit admin's memory
    r4 = client.post(
        "/api/ai/chat",
        headers=WAREHOUSE,
        json={"question": "那它的库存够卖几天？", "session_id": "sess-1"},
    )
    assert r4.status_code == 200
    wh_trace = " ".join(step["summary"] for step in r4.json()["graph_trace"])
    assert "继承短期记忆" not in wh_trace

    # Clearing session removes memory
    cleared = client.delete("/api/ai/chat/session/sess-1", headers=ADMIN)
    assert cleared.status_code == 200
    r5 = client.post(
        "/api/ai/chat",
        headers=ADMIN,
        json={"question": "那它的库存够卖几天？", "session_id": "sess-1"},
    )
    assert r5.status_code == 200
    assert "继承短期记忆" not in " ".join(step["summary"] for step in r5.json()["graph_trace"])


def test_ai_rate_limit_enforced(client, monkeypatch):
    monkeypatch.setattr(settings, "ai_rate_limit_per_minute", 2)
    for _ in range(2):
        res = client.post("/api/ai/chat", headers=ADMIN, json={"question": "FNSKU 是什么？"})
        assert res.status_code == 200
    blocked = client.post("/api/ai/chat", headers=ADMIN, json={"question": "FNSKU 是什么？"})
    assert blocked.status_code == 429


def test_copilot_followup_keeps_uploaded_excerpts_local(client, monkeypatch):
    def lookup(*args, **kwargs):
        return {
            "found": True, "rag_backend": "local", "retrieval_mode": "hybrid",
            "hits": [{"chunk_id": "kb_test_1", "heading": "核验", "source_file": "核验.md",
                      "snippet": "本地编号 HT8473", "bm25_score": 1, "vector_score": 1, "rrf_score": 1}],
        }

    prompts = []

    def capture(system, prompt, **kwargs):
        prompts.append(prompt)
        return kwargs["fallback_text"], "test"

    monkeypatch.setattr(copilot_graph, "search_library", lookup)
    monkeypatch.setattr(copilot_graph, "invoke_qwen_text", capture)

    def ask(text):
        response = client.post("/api/ai/chat", headers=ADMIN, json={"session_id": "local-doc", "question": text})
        assert response.status_code == 200
        return response.json()

    assert "HT8473" in ask("知识库里的核验流程是什么？")["summary"]
    assert not prompts
    # Stock normally needs no model. Also exercise the prompt path to check history isolation.
    monkeypatch.setattr(copilot_graph.facts, "bounded_summary", lambda *_: None)
    ask("查询 SKU-A400 的库存")
    assert "HT8473" not in prompts[-1]
    follow_up = ask("那它还能卖几天？")
    assert "查询 SKU-A400 的库存" in prompts[-1]
    assert "继承短期记忆 SKU-A400" in follow_up["graph_trace"][0]["summary"]
    assert "SKU=全局" in ask("所有商品的库存呢？")["graph_trace"][0]["summary"]
