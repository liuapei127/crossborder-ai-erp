"""No external model or database. Events hold queries at the actual contention points."""
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier, Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.ai.rag import milvus_store as store

rag = import_module("app.ai.rag.hybrid_rag")


def reader(search, revision=None):
    return SimpleNamespace(search=search, encoder_revision=revision, client=Mock())


def make_engine(monkeypatch, index, slots=8):
    monkeypatch.setattr(rag.settings, "rag_search_concurrency", slots)
    engine = rag.HybridRAGEngine()
    monkeypatch.setattr(engine, "_use_milvus", lambda: True)
    engine._prepare([rag.DocChunk("manual", "manual.md", "库存", "库存", ["库存"])])
    engine._index = index
    return engine


def test_eight_readers_overlap_without_sharing_authorized_rows(monkeypatch):
    gate = Barrier(8, timeout=5)

    def search(text, limit, extra):
        gate.wait()
        return {1: .92}

    engine = make_engine(monkeypatch, reader(search))

    def lookup(i):
        extra = [rag.DocChunk(f"id-{i}", "doc.md", "私有", "私有", ["私有"])]
        return engine.search("unknown", extra=extra)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lookup, range(8)))
    for i, result in enumerate(results):
        assert result["rag_backend"] == "milvus"
        assert [h["chunk_id"] for h in result["hits"]] == [f"id-{i}"]
    assert engine.metrics()["stages"]["vector_queue"]["samples"] == 8
    assert not engine._readers


def test_queue_limit_falls_back_without_poisoning_backend(monkeypatch):
    entered, release = Event(), Event()

    def search(*_):
        entered.set()
        assert release.wait(5)
        return {0: .9}

    index = reader(search)
    engine = make_engine(monkeypatch, index, slots=1)
    monkeypatch.setattr(rag.settings, "rag_queue_timeout_ms", 0)
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(engine.search, "库存")
        try:
            assert entered.wait(3)
            result = engine.search("库存")
            assert result["found"] and result["rag_backend"] == "fallback"
            assert engine.status() == "milvus" and engine.metrics()["vector_queue_timeouts"] == 1
            index.client.close.assert_not_called()
        finally:
            release.set()
        assert job.result()["rag_backend"] == "milvus"
    assert engine.search("库存")["rag_backend"] == "milvus"


@pytest.mark.parametrize("action", ["close", "rotate", "failure"])
def test_retired_index_disposed_only_after_last_reader(monkeypatch, action):
    entered, release = Event(), Event()

    def search(text, limit):
        if text == "failure":
            raise TimeoutError()
        entered.set()
        assert release.wait(6)
        if action == "rotate":
            raise TimeoutError("late error must not close the new generation")
        return {0: .9}

    old = reader(search, "old")
    current = reader(lambda *_: {0: .8}, "new")
    engine = make_engine(monkeypatch, old)
    monkeypatch.setattr(rag, "encoder_fingerprint", lambda: "old")
    monkeypatch.setattr(rag, "MilvusIndex", lambda _: current)
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(engine._semantic_hits, "slow", 4)
        try:
            assert entered.wait(3)
            if action == "close":
                engine.close()
            elif action == "rotate":
                monkeypatch.setattr(rag, "encoder_fingerprint", lambda: "new")
                assert engine._semantic_hits("new", 4) == {0: .8}
            else:
                assert engine._semantic_hits("failure", 4) is None
            old.client.close.assert_not_called()
        finally:
            release.set()
        assert job.result() is None
    old.client.close.assert_called_once_with()
    assert not engine._readers
    assert engine.status() == {"close": "pending", "rotate": "milvus", "failure": "fallback"}[action]
    current.client.close.assert_not_called()


def test_short_queries_batch_by_encoder_and_keep_input_order(monkeypatch):
    monkeypatch.setattr(rag.settings, "rag_query_batch_size", 3)
    batcher = store._QueryBatcher()
    entered, release = Event(), Event()
    batches = []

    def encode(texts):
        batches.append(texts)
        if texts == ["0"]:
            entered.set()
            assert release.wait(6)
        return [[int(t)] for t in texts]

    with ThreadPoolExecutor(5) as pool:
        first = pool.submit(batcher.query, "0", encode)
        try:
            assert entered.wait(3)
            jobs = [pool.submit(batcher.query, str(i), encode) for i in range(1, 4)]
            deadline = monotonic() + 3
            while True:
                with batcher._lock:
                    if batcher._pending and len(batcher._pending[0]) == 3:
                        break
                assert monotonic() < deadline
                sleep(.005)
            last = pool.submit(batcher.query, "4", encode)
        finally:
            release.set()
        assert [job.result() for job in [first, *jobs, last]] == [[0], [1], [2], [3], [4]]
    assert [len(b) for b in batches] == [1, 3, 1]
    assert batcher._pending is None
    with pytest.raises(ValueError):
        batcher.query("bad", lambda _: [])
    assert batcher.query("5", encode) == [5]


def test_manual_probe_failure_is_shared_and_retriable(monkeypatch):
    index = store.MilvusIndex.__new__(store.MilvusIndex)
    index._manual_ready = False
    index._manual_lock = store.Lock()
    index._checking = None
    started, release, joined = Event(), Event(), Event()

    def ready():
        started.set()
        assert release.wait(5)
        return False

    index.ready = Mock(side_effect=ready)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(index._check_manual)
        try:
            assert started.wait(3)
            wait_for_result = index._checking.result

            def wait(timeout=None):
                joined.set()
                return wait_for_result(timeout=timeout)

            monkeypatch.setattr(index._checking, "result", wait)
            second = pool.submit(index._check_manual)
            assert joined.wait(3)
        finally:
            release.set()
        assert first.result() is second.result() is False
    index.ready.assert_called_once()
    index.ready = Mock(return_value=True)
    assert index._check_manual() and index._check_manual()
    index.ready.assert_called_once()
