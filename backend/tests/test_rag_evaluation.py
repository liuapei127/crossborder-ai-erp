"""Regression metrics for the deterministic/local RAG index.

Run the stable offline suite with:
    python -m pytest tests/test_rag_evaluation.py -v

The optional report prints per-case ranks and latency:
    python -m pytest tests/test_rag_evaluation.py -v -s

The managed knowledge-center documents are evaluated separately against the
running demo API because they are local demo data, not test fixtures.
"""

import os
from time import perf_counter

import pytest

from app.ai.rag import hybrid_rag
from app.ai.rag.hybrid_rag import HybridRAGEngine
from app.core.config import settings
from tests.rag_eval_dataset import CASES, GLOSSARY_TERMS, MANAGED_PAIRS


def _heading_matches(hit: dict, expected: tuple[str, ...]) -> bool:
    haystack = f"{hit['heading']} {hit['snippet']}".lower()
    return any(term.lower() in haystack for term in expected)


def _evaluate(cases):
    # Force a deterministic local run even when the developer has Milvus enabled.
    original = settings.rag_backend
    settings.rag_backend = "local"
    try:
        engine = HybridRAGEngine()
        results = []
        for case in cases:
            started = perf_counter()
            result = engine.search(case.question, top_k=5)
            elapsed_ms = (perf_counter() - started) * 1000
            ranks = [i + 1 for i, hit in enumerate(result["hits"]) if _heading_matches(hit, case.expected_headings)]
            results.append((case, result, ranks, elapsed_ms))
        return results
    finally:
        settings.rag_backend = original


def test_rag_eval_dataset_is_nonempty():
    assert len(CASES) >= 10
    assert len(GLOSSARY_TERMS) >= 5


def test_business_cases_recall_at_five():
    cases = [case for case in CASES if case.should_find and case.kind not in {"colloquial", "glossary"}]
    results = _evaluate(cases)
    misses = [case.question for case, _, ranks, _ in results if not ranks]
    assert not misses, f"RAG Recall@5 misses: {misses}"


def test_out_of_scope_cases_are_rejected():
    results = _evaluate(case for case in CASES if not case.should_find)
    false_hits = [
        (case.question, result["hits"][0]["heading"] if result["hits"] else "")
        for case, result, _, _ in results
        if result["found"]
    ]
    assert not false_hits, f"RAG false positives: {false_hits}"


def test_glossary_cases_return_exact_definitions():
    for term in GLOSSARY_TERMS:
        result = hybrid_rag.search(f"{term} 是什么？", top_k=1)
        assert result["found"], term
        assert result["retrieval_mode"] == "glossary", term
        assert result["hits"][0]["snippet"].startswith(f"| {term} |"), term


def _report(label, ranks):
    n = len(ranks)
    print(f"{label} n={n} top1={ranks.count(1)/n:.1%} hit@5={sum(map(bool, ranks))/n:.1%} "
          f"mrr@5={sum(1/r for r in ranks if r)/n:.3f}")


def test_rag_report():
    from math import ceil
    results = _evaluate(CASES)
    for group in ('business', 'colloquial'):
        _report(group, [r[0] if r else 0 for case, _, r, _ in results if case.kind == group])
    times = sorted(t for _, _, _, t in results)
    print(f'p95_ms={times[ceil(len(times)*.95)-1]:.1f}')
    for case, result, ranks, elapsed in results:
        if case.kind == 'glossary':
            assert result['found'] and result['hits'], case.question
            status = result['retrieval_mode']
        elif not case.should_find:
            status = 'false-hit' if result['found'] else 'rejected'
        else:
            status = f'rank={ranks[0]}' if ranks else 'miss'
        print(f'[{status}] {elapsed:.1f} ms {case.question}')
    assert all(ranks for case, _, ranks, _ in results if case.kind == 'colloquial')


@pytest.mark.skipif(os.getenv('RAG_DEMO_EVAL') != '1', reason='opt in with RAG_DEMO_EVAL=1')
def test_managed_knowledge_eval_is_opt_in():
    import httpx

    with httpx.Client(base_url='http://127.0.0.1:8001/api/', timeout=60, trust_env=False) as api:
        assert api.get('health').raise_for_status().json()['database_target'] == 'demo'
        counts = []
        for column, label in [(2, 'precise'), (3, 'colloquial')]:
            ranks = []
            for case in MANAGED_PAIRS:
                title, heading = case[:2]
                q = case[column]
                data = api.get('ai/knowledge/search', params={'q': q, 'top_k': 5},
                               headers={'X-Demo-User': 'u-admin'}).raise_for_status().json()
                assert data['query'] == q and data['rag_backend'] == 'milvus'
                rank = next((i for i, h in enumerate(data['hits'], 1)
                             if h['source_file'].split(' · V')[0] == title
                             and h['heading'].endswith(heading)), 0)
                ranks.append(rank)
                print(label, rank or 'miss', q)
            _report(label, ranks)
            counts.append(sum(map(bool, ranks)))
        assert counts[0] == 15 and counts[1] >= 5, counts
