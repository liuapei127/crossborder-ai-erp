from unittest.mock import Mock

import pytest

from app.ai import memory
from app.ai.graphs import copilot_graph as graph
from app.core.config import settings
from app.core.security import MODULES, UserContext


@pytest.fixture
def ask(monkeypatch):
    monkeypatch.setattr(settings, 'redis_url', '')
    memory.reset_memory_cache()
    user = UserContext('test', 'admin', '管理员', 'admin', (), (), allowed_modules=MODULES)
    yield lambda q: graph.run_agent_10(None, user, {'question': q, 'session_id': 'test'})
    memory.reset_memory_cache()


def result(prefix):
    return dict(found=True, rag_backend='local', retrieval_mode='hybrid', hits=[
        dict(chunk_id=f'{prefix}#C{i:03}', source_file='售后手册', heading='退货质检',
             snippet=text, bm25_score=5, vector_score=.8, rrf_score=.03)
        for i, text in enumerate(['先核对凭证。', '良品分类。', '破损品不得上架。', '退款前须审批。'], 1)])


@pytest.mark.parametrize('question', [
    '广告预算调整需要谁审批？', '海外仓库存不足如何补货？', '仅退款需要哪些凭证？',
    '调预算由哪个部门负责审核？', '退货要准备什么材料？', '库存不足怎么申请补货？',
])
def test_implicit_procedure_uses_docs(ask, monkeypatch, question):
    lookup = Mock(return_value=result('kb_a'))
    monkeypatch.setattr(graph, 'search_library', lookup)
    answer = ask(question)
    assert lookup.call_count == 1 and question in lookup.call_args.args[0]
    assert answer.evidence and all(e.source_type == 'rag_document' for e in answer.evidence)


def test_local_turns_retrieve_again_and_recheck_version(ask, monkeypatch):
    lookup = Mock(side_effect=[result('kb_a')] * 3 + [result('kb_b')])
    monkeypatch.setattr(graph, 'search_library', lookup)
    monkeypatch.setattr(graph, 'invoke_qwen_text', Mock(side_effect=AssertionError('local only')))
    ask('退货质检流程是什么？')
    ask('那破损的呢？')
    answer = ask('还能重新卖吗？')
    assert lookup.call_count == 3 and '破损' in lookup.call_args.args[0]
    assert '破损品不得上架。' in answer.summary and '退款前须审批。' in answer.summary
    assert '破损品不得上架。' in answer.summary.splitlines()[0]
    assert len(answer.evidence) == 4
    assert all(f'[{e.source_id}]' in answer.summary for e in answer.evidence)
    assert '不得上架' not in str(memory.get_session_history('test', 'admin', 'test'))
    denied = ask('那谁审批？')
    assert denied.model_used == 'rag-refusal-guard' and not denied.evidence


@pytest.mark.parametrize('raw,expected', [
    ('["manual#C003"]', 'qwen:mock'),
    ('["manual#C999"]', 'local-citation-fallback'),
    ('["manual#C001"]免审批金额999元', 'local-citation-fallback'),
    ('[]', 'rag-refusal-guard'),
])
def test_public_selection(ask, monkeypatch, raw, expected):
    monkeypatch.setattr(graph, 'search_library', lambda *a, **kw: result('manual'))
    monkeypatch.setattr(graph, 'invoke_qwen_text', lambda *a, **kw: (raw, 'qwen:mock'))
    answer = ask('退货流程是什么？')
    assert answer.model_used == expected and '999' not in answer.summary
    if raw == '[]':
        assert not answer.evidence and '拒答' in answer.summary
    else:
        assert '退款前须审批。' in answer.summary
        assert all(f'[{e.source_id}]' in answer.summary for e in answer.evidence)
