from copy import deepcopy

import pytest

from app.ai.rag.reranker import rerank


def test_action_prefers_numbered_evidence_only_on_topic():
    glossary = {'source_file': '业务术语', 'snippet': '盘点差异是指账实不符'}
    pending = {'heading': '盘点差异（待确认）', 'snippet': '1. 必须登记盘点差异'}
    unrelated = {'heading': '1. 采购', 'snippet': '必须审批'}
    rule = {'source_file': '27-盘点差异SOP', 'snippet': '先核对账实，再登记'}
    plain = {'heading': '盘点差异', 'snippet': '先核对账实，再登记'}
    hits = [glossary, pending, unrelated, plain, rule]
    assert rerank('盘点差异如何处理？', '', hits)[:2] == [rule, plain]


def test_definition_prefers_glossary():
    rule = {'heading': '1. RMA', 'snippet': '必须登记'}
    term = {'title': '缩写', 'snippet': 'RMA 是指退货授权'}
    assert rerank('rma是什么意思', '', [rule, term]) == [term, rule]


def test_expansion_breaks_ties_but_not_at_the_expense_of_query():
    hits = [{'heading': name} for name in ('付款', '验收', '验收 质检')]
    assert rerank('如何验收', '付款 质检', hits) == hits[::-1]


def test_expanded_only_rule_cannot_displace_direct_evidence():
    indirect = {'heading': '1. 付款 质检 审核', 'snippet': '必须登记'}
    direct = {'snippet': '验收'}
    assert rerank('如何验收', '付款 质检 审核', [indirect, direct]) == [direct, indirect]


def test_question_about_steps_is_not_a_definition():
    glossary = {'title': '退款术语', 'snippet': '退款是指退还款项'}
    rule = {'heading': '退款', 'snippet': '一、必须复核'}
    assert rerank('退款流程是什么？', '', [glossary, rule]) == [rule, glossary]


def test_numbered_source_with_display_title():
    plain = {'title': '退货', 'snippet': '必须核对订单'}
    numbered = {**plain, 'source_file': '12_退货操作'}
    assert rerank('退货如何处理', '', [plain, numbered]) == [numbered, plain]


@pytest.mark.parametrize('query', ['', '库存', '介绍一下仓库', '怎么办？'])
def test_generic_keeps_retrieval_order(query):
    hits = [{}, {'heading': '1. 仓库库存', 'snippet': '必须复核'}]
    assert rerank(query, '库存操作规则', hits) == hits


def test_stable_bounded_permutation_preserves_objects_and_scores():
    first = {'snippet': '到货', 'rrf_score': 0.01}
    second = {'snippet': '到货', 'rrf_score': 0.03}
    tail = {'heading': '1. 到货', 'snippet': '到货必须登记'}
    hits = [{'heading': None}, first, second, first] + [{} for _ in range(28)] + [tail]
    before = deepcopy(hits)
    expected = [first, second, first, hits[0], *hits[4:]]
    for _ in range(2):
        result = rerank('到货怎么处理', '', hits)
        assert all(a is b for a, b in zip(result, expected, strict=True))
    assert hits == before
