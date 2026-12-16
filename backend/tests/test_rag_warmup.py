"""Control slow model loads with events, without importing BGE or contacting Milvus."""
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

rag = import_module("app.ai.rag.hybrid_rag")


def wait_for(engine, state):
    deadline = monotonic() + 5
    while engine.warmup_status()["state"] != state:
        assert monotonic() < deadline, engine.warmup_status()
        sleep(0.01)


@pytest.fixture
def engine(monkeypatch):
    instance = rag.HybridRAGEngine()
    monkeypatch.setattr(instance, "_use_milvus", lambda: True)
    monkeypatch.setattr(rag.settings, "rag_warmup_enabled", True)
    yield instance
    instance.close()


def test_local_test_and_opt_out_skip_warmup(monkeypatch):
    instance = rag.HybridRAGEngine()
    monkeypatch.setattr(rag, "Thread", lambda **kw: pytest.fail("unexpected loader"))
    monkeypatch.setattr(rag.settings, "rag_backend", "milvus")
    assert rag.settings.app_env == "test"
    instance.start_warmup()
    assert instance.status() == "local"
    monkeypatch.setattr(rag.settings, "rag_backend", "local")
    monkeypatch.setattr(rag.settings, "app_env", "demo")
    instance.start_warmup()
    monkeypatch.setattr(rag.settings, "rag_backend", "milvus")
    monkeypatch.setattr(rag.settings, "rag_warmup_enabled", False)
    instance.start_warmup()
    assert instance.warmup_status()["state"] == "disabled"
    assert instance.status() == "pending"


def test_cold_requests_do_not_wait_and_probe_uses_only_manuals(engine, monkeypatch):
    entered, release = Event(), Event()
    calls, loads = [], []

    def load(chunks):
        loads.append(chunks)
        entered.set()
        assert release.wait(10)
        return SimpleNamespace(client=SimpleNamespace(close=lambda: None),
                               search=lambda *args: calls.append(args) or {0: .85})

    monkeypatch.setattr(rag, "MilvusIndex", load)
    extra = [rag.DocChunk("extra", "extra.md", "库存", "库存", ["库存"])]
    with ThreadPoolExecutor(max_workers=4) as pool:
        try:
            pool.submit(engine.start_warmup).result(timeout=3)
            assert entered.wait(3)
            pool.submit(engine.start_warmup).result(timeout=2)
            assert engine.warmup_status()["state"] == "warming"
            assert engine.status() == "pending"
            jobs = [pool.submit(engine.search, "可用库存", extra=extra) for _ in range(4)]
            results = [job.result(timeout=3) for job in jobs]
            assert all(r["found"] and r["rag_backend"] == "fallback" for r in results)
            assert not calls and loads == [engine.chunks]
        finally:
            release.set()
    wait_for(engine, "ready")
    assert engine.warmup_status()["elapsed_ms"] >= 0
    assert calls == [("库存管理", 1)]
    assert engine.metrics()["backend"] == {"fallback": 4}
    assert engine.search("可用库存", extra=extra)["rag_backend"] == "milvus"
    assert calls[-1][2] is extra
    assert engine.status() == "milvus" and len(loads) == 1


@pytest.mark.parametrize("fail_load", [True, False])
def test_warmup_failure_backs_off_then_retries_in_background(engine, monkeypatch, fail_load):
    loads, closed = [], Event()

    def probe(*_):
        if len(loads) == 1:
            raise TimeoutError("private endpoint")
        return {}

    def load(_chunks):
        loads.append(True)
        if len(loads) == 1 and fail_load:
            raise TimeoutError("private endpoint")
        return SimpleNamespace(client=SimpleNamespace(close=closed.set), search=probe)

    monkeypatch.setattr(rag, "MilvusIndex", load)
    engine.start_warmup()
    wait_for(engine, "failed")
    assert engine.status() == "fallback"
    assert "private endpoint" not in str(engine.warmup_status())
    if not fail_load:
        assert closed.wait(3)
    engine.start_warmup()
    assert engine.search("可用库存")["rag_backend"] == "fallback"
    assert len(loads) == 1
    engine._retry_after = monotonic() - 1
    assert engine.search("可用库存")["rag_backend"] == "fallback"
    wait_for(engine, "ready")
    assert engine.search("可用库存")["rag_backend"] == "milvus"
    assert len(loads) == 2


def test_failed_manual_probe_preserves_authorized_upload_search(engine, monkeypatch):
    from app.ai.rag.milvus_store import SearchScores

    # Keep the corpus fixed so real manual edits and reranking cannot hide the upload.
    engine._prepare([rag.DocChunk("manual", "manual.md", "库存", "库存", ["库存"])])
    extra = [rag.DocChunk("extra", "extra.md", "补货", "补货", ["补货"])]

    def search(_text, _limit, uploads=None):
        if uploads is None:
            return None
        assert uploads is extra
        scores = SearchScores()
        scores[len(engine.chunks)] = .9
        scores.fallback_rows.update(range(len(engine.chunks)))
        return scores

    index = SimpleNamespace(client=SimpleNamespace(close=lambda: None), search=search)
    monkeypatch.setattr(rag, "MilvusIndex", lambda _: index)
    engine.start_warmup()
    wait_for(engine, "degraded")
    assert engine.status() == "fallback"
    result = engine.search("zzzzunknown", extra=extra)
    assert result["partial_fallback"] and result["rag_backend"] == "milvus"
    assert any(h["chunk_id"] == "extra" and h["vector_score"] == .9 for h in result["hits"])


def test_close_invalidates_inflight_loader_across_lifespans(engine, monkeypatch):
    entered, release, closed = Event(), Event(), Event()

    def slow_load(_chunks):
        entered.set()
        assert release.wait(10)
        return SimpleNamespace(client=SimpleNamespace(close=closed.set), search=lambda *_: None)

    monkeypatch.setattr(rag, "MilvusIndex", slow_load)
    engine.start_warmup()
    try:
        assert entered.wait(3)
        engine.close()
        assert engine.warmup_status()["state"] == "disabled"
        current = SimpleNamespace(client=SimpleNamespace(close=lambda: None), search=lambda *_: {})
        monkeypatch.setattr(rag, "MilvusIndex", lambda _: current)
        engine.start_warmup()
        wait_for(engine, "ready")
    finally:
        release.set()
    assert closed.wait(3)
    assert engine._index is current and engine.status() == "milvus"
