from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.ai.rag import milvus_store as store
from app.ai.rag.timing import measure


@pytest.fixture
def cache(monkeypatch):
    cache = store._QueryCache(capacity=2, ttl=10)
    monkeypatch.setattr(store, "_query_cache", cache)
    return cache


def test_fixed_expiry_lru_and_private_keys(cache, monkeypatch):
    now = 0
    monkeypatch.setattr(store, "monotonic", lambda: now)
    encoder = Mock()
    encoder.query.side_effect = lambda text: [float(len(text))]

    def query(text):
        return cache.query(encoder, "model", text)

    query("private query")[0] = -1
    query("b")
    now = 9
    assert query("private query") == [13.0]
    query("c")
    assert query("private query") == [13.0]
    assert encoder.query.call_count == 3
    assert len(cache.entries) == 2
    assert all(isinstance(k, bytes) and len(k) == 32 for k in cache.entries)
    assert "private query" not in repr(vars(cache))
    now = 10
    query("private query")
    assert encoder.query.call_count == 4


def test_concurrent_queries_share_only_same_fingerprint(cache):
    encoder = Mock()
    encoder.query.side_effect = [[1.0], [2.0]]
    start = Barrier(8, timeout=5)

    def run(_):
        start.wait()
        return cache.query(encoder, "r1", "q")

    with ThreadPoolExecutor(max_workers=8) as pool:
        vectors = list(pool.map(run, range(8)))
    assert vectors == [[1.0]] * 8
    assert len({id(v) for v in vectors}) == 8
    encoder.query.assert_called_once_with("q")
    assert cache.query(encoder, "r2", "q") == [2.0]


@pytest.mark.parametrize("invalid", [[], [float("nan")], [float("inf")], ["private query"]])
def test_invalid_embedding_retries_with_request_local_timings(cache, monkeypatch, invalid):
    encoder, client = Mock(), Mock()
    monkeypatch.setattr(store, "encoder_for_process", lambda snapshot: encoder)
    monkeypatch.setattr(store, "connect", lambda database: client)
    index = store.MilvusIndex([SimpleNamespace(chunk_id="m", heading="h", content="c")])
    extra = [SimpleNamespace(chunk_id="a#1", vector_collection=store.managed_collection_name("a"))]
    encoder.query.side_effect = [invalid, [1.0]]
    client.query.side_effect = TimeoutError()
    client.search.side_effect = TimeoutError()

    with measure() as failed:
        assert index.search("private query", 1, extra) is None
    assert not cache.entries
    client.query.assert_not_called()
    client.search.assert_not_called()

    with measure() as retried:
        assert index.search("private query", 1, extra) is None
    assert set(failed) == {"embedding"}
    assert set(retried) == {"embedding", "manual_search", "managed_search"}
    assert all(duration >= 0 for duration in retried.values())
    assert encoder.query.call_count == 2
    assert client.search.call_args.args[0] == extra[0].vector_collection


def test_timed_failures_retry_and_masks_on_cache_hit(cache, monkeypatch):
    stages = []

    @contextmanager
    def record(name):
        try:
            yield
        finally:
            stages.append(name)

    monkeypatch.setattr(store, "stage", record)
    encoder, client = Mock(), Mock()
    monkeypatch.setattr(store, "encoder_for_process", lambda snapshot: encoder)
    monkeypatch.setattr(store, "connect", lambda database: client)
    manual = SimpleNamespace(chunk_id="m", heading="h", content="c")
    index = store.MilvusIndex([manual])
    # Initialization precedes the timed search and should only happen once per index.
    assert stages == ["encoder_load", "milvus_connect"]
    stages.clear()
    name = store.managed_collection_name("a")
    extra = [SimpleNamespace(chunk_id="a#1", vector_collection=name)]
    encoder.query.side_effect = [TimeoutError(), [0.5]]
    client.query.return_value = [{"chunk_id": "m"}]
    hits = [[{"chunk_id": "a#1", "distance": 0.8}, {"chunk_id": "a#2", "distance": 0.9}]]
    manual_results = Mock(side_effect=[TimeoutError(), [[]], [[]]])
    managed_results = Mock(side_effect=[hits, TimeoutError(), hits])
    client.search.side_effect = lambda collection, **kw: (manual_results if collection == index.name else managed_results)()
    assert index.search("q", 2, extra) is None
    assert stages == ["embedding"] and not cache.entries
    scores = index.search("q", 2, extra)
    assert scores == {1: 0.8} and scores.fallback_rows == {0}
    scores = index.search("q", 2, extra)
    assert scores == {} and scores.fallback_rows == {1}
    extra[0].chunk_id = "a#2"
    assert index.search("q", 2, extra) == {1: 0.9}
    assert encoder.query.call_count == 2
    assert stages[0] == 'embedding'
    for i in range(1, 10, 3):
        assert stages[i] == 'embedding' and sorted(stages[i+1:i+3]) == ['managed_search', 'manual_search']
    monkeypatch.setattr(store.settings, "bge_model_revision", "different-" + index.encoder_revision)
    assert index.search("q", 2, extra) is None
    assert client.search.call_count == 6
