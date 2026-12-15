from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace

rag = import_module('app.ai.rag.hybrid_rag')


def chunk(key, text, parent=''):
    return rag.DocChunk(key, '制度 · V1', '条件', text, rag._tokenize_mixed(parent + ' ' + text), parent_context=parent)


def test_reader_rotation_and_outage(monkeypatch):
    engine = rag.HybridRAGEngine()
    engine._prepare([chunk('a', '库存')])
    monkeypatch.setattr(engine, '_use_milvus', lambda: True)
    closed = []
    old = SimpleNamespace(encoder_revision='old', client=SimpleNamespace(close=lambda: closed.append(True)))
    engine._index = old
    current = SimpleNamespace(encoder_revision='new', search=lambda *_: None)
    monkeypatch.setattr(rag, 'encoder_fingerprint', lambda: 'new', raising=False)
    monkeypatch.setattr(rag, 'MilvusIndex', lambda _: current)
    assert engine.search('库存')['rag_backend'] == engine.status() == 'fallback'
    assert closed == [True] and engine._index is current
    current.search = lambda *_: {}
    result = engine.search('库存')
    assert result['rag_backend'] == engine.status() == 'milvus'
    assert result['hits'][0]['vector_score'] == 0


def test_partial_rows(monkeypatch):
    class Partial(dict):
        fallback_rows = {1}

    engine = rag.HybridRAGEngine()
    engine._prepare([chunk('a', '库存'), chunk('b', '库存'), chunk('c', '退款')])
    monkeypatch.setattr(engine, '_semantic_hits', lambda *_: Partial({2: 0.9}))
    hits = engine.search('库存')['hits']
    assert {h['chunk_id']: h['vector_score'] for h in hits} == {'a': 0, 'b': 1, 'c': 0.9}
    engine.chunks[1].tokens = []  # local cosine alone cannot pass the semantic gate
    assert 'b' not in [h['chunk_id'] for h in engine.search('库存')['hits']]
    assert engine.metrics()['fallback'] == 2


def test_shared_sections(tmp_path):
    from app.ai.rag.chunking import split_sections

    text = '# 年假\n## 条件\n五天。\n~~~~\n# fake\n~~~\n## fake\n~~~~\n# 其他\n无。'
    path = tmp_path / '制度.md'
    path.write_text(text, encoding='utf8')
    engine = rag.HybridRAGEngine()
    chunks = engine._chunk_markdown(path)
    parts = split_sections('制度', text)
    assert [p['heading'] for p in parts] == [c.heading for c in chunks] == ['年假', '条件', '其他']
    assert '年假' in parts[1]['parent_context'] and not parts[2]['parent_context']
    assert '无。' in parts[-1]['content']
    engine._prepare(chunks)
    assert any('五天' in h['snippet'] for h in engine.search('年假')['hits'])


def test_neighbors_and_title():
    engine = rag.HybridRAGEngine()
    engine._prepare([chunk('a#C001', '禁止外传'), chunk('b#C001', '仅限正式员工'),
                     chunk('b#C002', '五天'), chunk('b#C003', '其他规定', '其他')])
    snippet = engine.search('五天')['hits'][0]['snippet']
    assert '仅限正式员工' in snippet and 'b#C001' in snippet and len(snippet) <= 420
    assert '禁止外传' not in snippet and '其他规定' not in snippet
    engine.chunks[2].source_file = '年假 · V1'
    assert engine._rank('年假', 1, {2: 0.9})['found']


def test_metrics_once_per_request():
    engine = rag.HybridRAGEngine()
    engine._prepare([chunk('a', '库存')])
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: engine.search('private', extra=[chunk('b', 'private')]), range(12)))
    engine.search('private', top_k=0)
    stats = engine.metrics()
    assert stats['count'] == 13 and stats['hit'] == 12 and sum(stats['backend'].values()) == 13
    assert 0 <= stats['p50_ms'] <= stats['p95_ms'] and 'private' not in str(stats)
