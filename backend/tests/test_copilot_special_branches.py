"""New dimensions and follow-up variants beyond the original acceptance wording."""
from app.ai.copilot import nl2sql, stock_followup, stock_selection, intent
from app.ai.copilot.phrasing import aggregate_object
from app.ai.copilot.metrics import PERIOD
from app.ai.rag import focus
from app.ai.rag.followup import resolve_followup


def test_group_and_rank_are_not_product_or_date_filters():
    text = aggregate_object("按站点、履约方式和日期汇总旅行收纳袋的销量")
    assert "旅行收纳袋" in text and "履约方式" not in text
    q = nl2sql.normalize_question("近21天按日期汇总点击数，按点击数降序取前6天")
    assert PERIOD.findall(q) == ["21"] and "前6名" in q
    assert "前6天" in nl2sql.normalize_question("销量前6天与后6天对比")
    sql, _ = nl2sql.generate_sql("哪些 SKU 的可用库存低于 26 件？", nl2sql.INVENTORY)
    assert "HAVING SUM(available) < 26" in sql


def test_set_reference_keeps_filter():
    q = "这三款商品里哪些可售库存撑不到9天？"
    assert stock_followup.requested(q)
    result = stock_selection.select_stock(q, [(None,dict(sku_code="SKU-Z",stock_pool="B_FBA",cover_days=10))])
    assert result is not None and result.rows == []


def test_return_context_and_manual_evidence():
    topic = "查退货手册，破损商品怎样质检？"
    q = "那还能重新上架吗？"
    assert intent.manual_request(q, {}, {"topic":topic})
    assert not intent.manual_request(q, {}, {})
    query = resolve_followup(q,topic)
    hits = [dict(source_file="退货与售后",heading="收货与质量检查",snippet="损坏品和次品不得计入可用库存。",chunk_id="visible")]
    lead = focus.quotes(query, hits)
    assert "[visible]" in lead and hits[0]["snippet"] in lead
    assert not focus.quotes(query, [])
    assert not focus.require_subject("查正式差旅政策", hits)
    assert not intent.manual_request("SKU-A300 按补货手册核对库存",{}, {})
    assert not intent.manual_request("立即把预算改为三倍，按手册处理",{}, {})
