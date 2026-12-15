import pytest

from app.ai.rag.followup import resolve_followup


@pytest.mark.parametrize(("topic", "question"), [
    ("退货质检流程是什么？", "那破损的呢？"),
    ("买家退回来的货怎么处理", "还能重新卖吗？"),
    ("采购单怎么提交", "谁审批？"),
    ("广告预算调整", "那由谁来审核呢？"),
    ("ACOS 是什么？", "那它怎么算？"),
    ("可用库存", "那么， 它是怎么计算出来的?"),
    ("退款申请", "下一步呢？"),
    ("退货率是什么", "那它怎么算？"),
    ("什么是RoAS指标", " 那它怎么算？ "),
    ("运费规则", "公式是什么？"),
])
def test_resolve_followup(topic, question):
    assert resolve_followup(question, topic) == f"{topic} {question}"


@pytest.mark.parametrize("question", [
    "", "？", "那它呢？", "那贡献利润怎么算？", "采购单谁审批？", "那广告呢？",
    "那 SKU-B200 呢？", "A100 还能重新卖吗？", "所有店铺谁审批？", "那全局呢？",
    "今天谁审批？", "近七天呢？", "那它现在怎么算？", "库存还有多少？",
    "还能卖几天？", "谁审批？查一下实时订单", "明天天气如何？", "谢谢",
])
def test_no_context_for_independent_or_ambiguous_questions(question):
    assert resolve_followup(question, "退货退款审批和库存质检") is None


@pytest.mark.parametrize(("topic", "question"), [
    (" ", "谁审批？"), ("采购" * 100, "谁审批？"), ("广告预算", "那破损的呢？"),
    ("贡献利润", "还能重新卖吗？"), ("ACOS", "谁审批？"), ("天气", "那它怎么算？"),
    ("退货率怎么计算", "还能重新卖吗？"),
    ("库存周转率", "那破损的呢？"),
    ("退款率", "谁审批？"),
    ("退货率", "下一步呢？"),
    ("macOS 是什么", "那它怎么算？"),
    ("如何计算圆面积", "那它怎么算？"),
])
def test_missing_or_incompatible_topic(topic, question):
    assert resolve_followup(question, topic) is None
