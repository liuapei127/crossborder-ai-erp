"""Exercise failure and recovery without a live Milvus server or external LLM."""
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Event
from time import monotonic, perf_counter, sleep
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from app import main
from app.ai import gateway
from app.ai.graphs import copilot_graph
from app.ai.rag.deadline import ReadBudget, remaining
from tests.copilot_cases import BUYER, CASES, client

rag = import_module("app.ai.rag.hybrid_rag")


def wait_until(condition):
    deadline = monotonic() + 3
    while not condition():
        assert monotonic() < deadline
        sleep(.005)


def test_slow_worker_cannot_publish_late_or_accumulate():
    gate, entered = Event(), Event()
    budget = ReadBudget(1)

    def slow():
        entered.set()
        gate.wait(5)
        return {"late": True}

    try:
        with pytest.raises(TimeoutError):
            budget.call(slow, perf_counter() + .15)
        assert entered.is_set()
        with pytest.raises(ConnectionError):
            budget.call(lambda: pytest.fail("saturated request ran"))
        assert budget.metrics() == {"read_timeouts": 1, "read_rejections": 1, "active_reads": 1}
    finally:
        gate.set()
    wait_until(lambda: not budget.metrics()["active_reads"])
    assert budget.call(lambda: {"ok": True}) == {"ok": True}
    assert remaining(100) == 100
    with pytest.raises(TimeoutError):
        budget.call(lambda: pytest.fail("expired request ran"), perf_counter() - 1)
    budget._workers.shutdown()


def test_copilot_and_direct_search_stop_waiting(client, monkeypatch):
    entered, release = Event(), Event()

    def slow(*args, **kwargs):
        entered.set()
        release.wait(5)
        return {"found": False, "hits": [], "rag_backend": "local"}

    monkeypatch.setattr(rag.settings, "rag_lookup_timeout_seconds", .15)
    monkeypatch.setattr(copilot_graph, "search_library", slow)
    monkeypatch.setattr(gateway, "search_library", slow)
    before = rag.reads.metrics()["read_timeouts"]
    try:
        with ThreadPoolExecutor(2) as pool:
            try:
                first = pool.submit(client.post, "/api/ai/chat", headers=BUYER,
                                    json={"question": CASES["J01"]["question"]})
                assert entered.wait(2)
                direct = pool.submit(client.get, "/api/ai/knowledge/search?q=sku", headers=BUYER)
                answer = first.result(timeout=2).json()
                assert direct.result(timeout=2).status_code == 504
                assert answer["answer_status"] == "partial" and "FBA-US" in answer["summary"]
                assert all(item["source_type"] == "domain_tool" for item in answer["evidence"])
                assert rag.reads.metrics()["read_timeouts"] == before + 2
            finally:
                release.set()
    finally:
        wait_until(lambda: rag.reads.metrics()["active_reads"] == 0)


def test_failure_retirement_backoff_and_recovery_without_traffic(monkeypatch):
    engine = rag.HybridRAGEngine()
    engine.ensure_indexed()
    monkeypatch.setattr(engine, "_use_milvus", lambda: True)
    monkeypatch.setattr(rag.settings, "rag_warmup_enabled", True)
    monkeypatch.setattr(main, "hybrid_rag", engine)
    old = SimpleNamespace(client=Mock(), probe=Mock(side_effect=ConnectionError("private endpoint")))
    engine._index = old
    recovered = SimpleNamespace(client=Mock(), probe=lambda: True, search=lambda *_: {0: .9})
    load = Mock(return_value=recovered)
    monkeypatch.setattr(rag, "MilvusIndex", load)
    api = TestClient(main.app)
    lifetime = engine._lifetime
    engine.probe(lifetime)
    old.client.close.assert_called_once()
    result = api.get("/api/health/rag?require_ready=true")
    assert result.status_code == 503 and "private endpoint" not in result.text
    assert result.json()["probe_failures"] == 1 and result.json()["retry_in_seconds"] > 0
    assert api.get("/api/health/rag").status_code == 200
    engine.probe(lifetime)
    load.assert_not_called()
    engine._retry_after = monotonic() - 1
    engine.probe(lifetime)
    wait_until(lambda: engine.status() == "milvus")
    ready = api.get("/api/health/rag?require_ready=true")
    assert ready.status_code == 200 and ready.json()["recoveries"] == 1
    assert ready.json()["requests"] == 0
    engine._last_probe -= 1000
    assert not engine.health()["ready"] and engine.health()["probe_stale"]
    engine.probe(lifetime)
    assert engine.health()["ready"]
    engine.close()
    engine.probe(lifetime)
    load.assert_called_once()
    recovered.client.close.assert_called_once()


def test_background_monitor_stops_with_lifespan(monkeypatch):
    engine = rag.HybridRAGEngine()
    monkeypatch.setattr(main, "hybrid_rag", engine)
    monkeypatch.setattr(engine, "_use_milvus", lambda: True)
    monkeypatch.setattr(engine, "start_warmup", lambda: None)
    monkeypatch.setattr(rag.settings, "rag_probe_interval_seconds", .01)
    called = Event()
    monkeypatch.setattr(engine, "probe", lambda _: called.set())
    with TestClient(main.app):
        assert called.wait(3)
    called.clear()
    assert not called.wait(.08)


def test_health_reports_full_and_partial_fallback_without_query_text(monkeypatch):
    engine = rag.HybridRAGEngine()
    monkeypatch.setattr(engine, "_use_milvus", lambda: True)
    from app.ai.rag.milvus_store import SearchScores
    scores = SearchScores()
    scores[0] = .9
    scores.fallback_rows.add(1)
    monkeypatch.setattr(engine, "_semantic_hits", Mock(side_effect=[None, scores, {}]))
    for _ in range(3):
        engine.search("private123")
    snapshot = engine.health()
    assert snapshot["requests"] == 3 and snapshot["fallbacks"] == 2
    assert snapshot["fallback_rate"] == pytest.approx(2 / 3)
    assert snapshot["p95_ms"] >= snapshot["p50_ms"] >= 0
    assert "private123" not in str(snapshot)
