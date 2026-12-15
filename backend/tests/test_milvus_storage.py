import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.ai.rag import milvus_store as store


def chunk(key, collection=None):
    return SimpleNamespace(chunk_id=key, vector_collection=collection, heading='h', content='c')


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(store.settings, 'bge_model_path', 'BAAI/bge-large-zh-v1.5')
    monkeypatch.setattr(store.settings, 'bge_model_revision', 'bge-large-zh-v1.5-r1')
    fake = Mock()
    fake.has_collection.return_value = False
    fake.query.return_value = []
    fake.search.return_value = [[]]
    monkeypatch.setattr(store, 'connect', lambda database: fake)
    monkeypatch.setitem(sys.modules, 'pymilvus', SimpleNamespace(DataType=Mock()))
    monkeypatch.setitem(sys.modules, 'app.ai.rag.generation_gc', SimpleNamespace(register_generation=fake.register))
    model = Mock(side_effect=lambda path: Mock(model_path=path, encode=lambda texts: [[1]] * len(texts)))
    monkeypatch.setattr(store, 'LocalBGE', model)
    store._cached_encoder.cache_clear()
    yield fake
    store._cached_encoder.cache_clear()


def test_model_cache_and_switch(client, monkeypatch):
    index = store.MilvusIndex([])
    assert index.encoder is store.encoder_for_process()
    monkeypatch.setattr(store.settings, 'bge_model_revision', 'new')
    other = store.MilvusIndex([])
    assert other.encoder is not index.encoder
    assert other.encoder_revision != index.encoder_revision
    assert other.search('q', 1, [chunk('old#1')]) is None
    client.search.assert_not_called()


def test_sources_retry_independently(client):
    reader = store.MilvusIndex([chunk('manual')])
    client.query.assert_not_called()
    current = store.managed_collection_name('a')
    extra = [chunk('a#1', current), chunk('b#1', ''), chunk('c#1', 'wrong'), chunk('legacy#1')]
    def initial(name, **kwargs):
        if name == current:
            return [[{'chunk_id': 'a#1', 'distance': .9}]]
        raise TimeoutError()
    client.search.side_effect = initial
    scores = reader.search('q', 3, extra)
    assert scores == {1: .9} and scores.fallback_rows == {0, 2, 3, 4}
    client.query.return_value = [{'chunk_id': 'manual'}]
    client.search.reset_mock()
    client.search.side_effect = lambda name, **kw: [[{'chunk_id': 'legacy#1', 'distance': .7},
        {'chunk_id': 'b#1', 'distance': 1}]] if name == store.MANAGED_COLLECTION else [[]]
    scores = reader.search('q', 3, extra)
    assert scores == {4: .7} and scores.fallback_rows == {2, 3}
    assert any(c.kwargs.get('filter') == 'revision in ["legacy"]' for c in client.search.call_args_list)


def test_empty_vs_unavailable(client):
    reader = store.MilvusIndex([])
    extra = [chunk('a#1', store.managed_collection_name('a'))]
    assert reader.search('q', 1, extra) == {}
    client.search.side_effect = TimeoutError()
    assert reader.search('q', 1, extra) is None


def test_fresh_generation_and_snapshot(client, monkeypatch):
    client.query.return_value = [{'chunk_id': 'a#1'}]
    fingerprint = store.encoder_fingerprint()
    client.load_collection.side_effect = lambda *a, **kw: monkeypatch.setattr(store.settings, 'bge_model_path', 'other')
    first = store.publish_vectors([chunk('a#1')])
    assert fingerprint in first
    store.LocalBGE.assert_called_once_with('BAAI/bge-large-zh-v1.5')
    client.register.assert_called_once_with(first)
    calls = [call[0] for call in client.mock_calls]
    assert calls.index('create_collection') < calls.index('register') < calls.index('upsert')
    monkeypatch.setattr(store.settings, 'bge_model_path', 'BAAI/bge-large-zh-v1.5')
    assert first != store.publish_vectors([chunk('a#1')])
    client.drop_collection.assert_not_called()


@pytest.mark.parametrize('failure', ['collision', 'create', 'register', 'batch', 'verify'])
def test_cleanup_only_owned_generations(client, failure):
    client.has_collection.return_value = failure == 'collision'
    error = RuntimeError('original')
    if failure == 'create':
        client.create_collection.side_effect = error
    if failure == 'register':
        client.register.side_effect = error
    if failure == 'batch':
        client.upsert.side_effect = [None, error]
    client.drop_collection.side_effect = RuntimeError('cleanup')
    client.close.side_effect = RuntimeError('close')
    with pytest.raises(RuntimeError) as exc:
        store.publish_vectors([chunk(f'a#{i}') for i in range(5)])
    assert str(exc.value) not in {'cleanup', 'close'}
    if failure in {'create', 'register', 'batch'}:
        assert exc.value is error
    if failure in {'collision', 'create'}:
        client.drop_collection.assert_not_called()
        client.upsert.assert_not_called()
    else:
        client.drop_collection.assert_called_once()
        assert client.drop_collection.call_args.args[0] == client.create_collection.call_args.args[0]
