import math
import os
from types import SimpleNamespace

import pytest

from app.ai.rag.hybrid_rag import DocChunk, HybridRAGEngine, _tokenize_mixed
from app.ai.rag import library
from app.core.config import settings
from tests.rag_eval_dataset import MANAGED_PAIRS
from tests.rag_holdout import POSITIVES


def test_scope_isolation_and_timing(monkeypatch):
    engine = HybridRAGEngine()
    engine.ensure_indexed()
    first = DocChunk('private#C001', 'test', 'test', 'private823 first', ['private823'])
    other = DocChunk('next#C001', 'test', 'test', 'private823 second', ['private823'])
    for chunk in [first, first, other]:
        result = engine.search('private823', extra=[chunk])
        assert [h['chunk_id'] for h in result['hits']] == [chunk.chunk_id]
    assert not engine.search('private823')['found']
    stats = engine.metrics()
    assert stats['lexical_cache_hits'] == 1
    assert all(stats['stages'][key]['samples'] == 4 for key in
               ('rewrite', 'lexical_index', 'semantic_total', 'lexical_fusion', 'rerank'))
    assert 'private823' not in str(stats)
    import time
    future = time.monotonic() + 301
    monkeypatch.setattr(time, 'monotonic', lambda: future)
    engine.search('private823', extra=[first])
    assert engine.metrics()['lexical_cache_hits'] == 1


def test_one_semantic_call_and_limit(monkeypatch):
    engine = HybridRAGEngine()
    calls = []
    monkeypatch.setattr(engine, '_semantic_hits', lambda q, k: calls.append(q))
    question = '广告烧钱了，先查哪些数据？'
    result = engine.search(question, top_k=1)
    assert len(calls) == 1 and calls[0].startswith(question) and '诊断' in calls[0]
    assert result['found'] and len(result['hits']) == 1


@pytest.mark.skipif(os.getenv('RAG_DEMO_EVAL') != '1', reason='requires local demo API')
def test_demo_section_benchmark():
    import httpx
    from tests.test_rag_evaluation import _report

    with httpx.Client(base_url='http://127.0.0.1:8001/api/', timeout=60, trust_env=False) as api:
        assert api.get('health').raise_for_status().json()['database_target'] == 'demo'
        ranks = []
        for title, heading, q in POSITIVES:
            data = api.get('ai/knowledge/search', params={'q': q, 'top_k': 5},
                           headers={'X-Demo-User': 'u-admin'}).raise_for_status().json()
            assert data['query'] == q and data['rag_backend'] == 'milvus' and not data.get('partial_fallback')
            ranks.append(next((i for i, h in enumerate(data['hits'], 1)
                               if h['source_file'].split(' · V')[0] == title
                               and h['heading'].endswith(heading)), 0))
        _report('holdout', ranks)
        assert sum(map(bool, ranks)) >= 28
