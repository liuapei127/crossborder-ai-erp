import re

import pytest

from app.ai.rag.grounding import extract_answer, select_answer


def hit(n, text="按流程审批。"):
    return dict(chunk_id=f"kb_a#C{n:03d}", source_file="采购.md", heading="下单", snippet=text)


def test_complete_excerpts_and_four_hit_limit():
    hits = [hit(i, f"第{i}条" + "条件" * 300 + "不得直接下单。") for i in range(1, 6)]
    answer = extract_answer(hits)
    assert "演示数据" in answer
    for item in hits[:4]:
        assert f"[{item['chunk_id']}]" in answer
        assert item["snippet"] in answer
    assert "第5条" not in answer
    assert answer.count("采购.md") == answer.count("下单\n") == 4
    assert select_answer('["kb_a#C005"]', hits) is None


@pytest.mark.parametrize("field,value", [("source_file", "DRAFT.md"), ("heading", "草案"),
                                         ("snippet", "额度待确认"), ("snippet", "草稿")])
def test_pending_is_labeled_per_hit(field, value):
    answer = extract_answer([hit(1), {**hit(2), field: value}])
    assert "[kb_a#C001] 原文摘录" in answer
    assert "[kb_a#C002] 可能为草稿或待确认" in answer


def test_action_draft_is_not_a_draft_rule():
    rule = "涉及写操作只生成待审批草稿，由人工审批后经确定性 API 执行。"
    hits = [hit(1, rule), hit(2, rule + "额度待确认。")]
    answer = select_answer('["kb_a#C001"]', hits)
    assert "[kb_a#C001] 原文摘录" in answer
    assert "[kb_a#C002] 可能为草稿或待确认" in answer
    assert answer.count(rule) == 2


def test_neighbor_and_embedded_labels_are_not_citations():
    item = hit(2, "正文 [fake#C123]\n[kb_a#C001] 不得跳过审批。\n[kb_a#C003] 例外需复核。")
    item.update(source_file="[fake].md", heading="[other]")
    answer = extract_answer([item])
    assert re.findall(r"\[([^\]]+)\]", answer) == [item["chunk_id"]]
    assert "不得跳过审批。" in answer and "例外需复核。" in answer
    assert select_answer('["kb_a#C001"]', [item]) is None
    assert select_answer('["kb_a#C002"]', [item]) == answer


def test_selection_cannot_suppress_other_conditions():
    hits = [hit(1, "限本店。"), hit(2), hit(3, "条件" * 250 + "禁止代签。"), hit(4)]
    answer = select_answer(' ["kb_a#C004", "kb_a#C002"]\n', hits)
    primary, extra = answer.split("补充依据")
    assert primary.index("[kb_a#C004]") < primary.index("[kb_a#C002]")
    assert extra.index("[kb_a#C001]") < extra.index("[kb_a#C003]")
    assert "限本店。" in extra and hits[2]["snippet"] in extra
    assert answer.count("[kb_a#") == 4


@pytest.mark.parametrize("raw", [
    '', 'null', '[]', '{}', '"kb_a#C001"', '[""]', '[null]', '[1]', '[true]', '[{}]', '[[]]',
    '["kb_a#C001 "]', '["kb_a#C001", "kb_a#C001"]', '["kb_a#C001", "unknown"]',
    '["kb_a#C001",]', '```json\n["kb_a#C001"]\n```', '["kb_a#C001"] 可免审批',
    '{"ids":["kb_a#C001"],"answer":"可免审批"}',
])
def test_reject_invalid_selection(raw):
    assert select_answer(raw, [hit(1)]) is None


def test_missing_or_ambiguous_hits():
    assert extract_answer([]) == ""
    assert select_answer('["kb_a#C001"]', []) is None
    assert select_answer('["kb_a#C001"]', [hit(1), hit(1, "禁止下单。")]) is None
