from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.ai.graphs.copilot_graph import build_copilot_graph
from app.ai.rag import hybrid_rag
from app.ai.rag.hybrid_rag import DocChunk, HybridRAGEngine, _tokenize_mixed
from app.ai.rag.milvus_store import MilvusIndex, collection_name
from app.core.config import settings
from app.core.security import MODULES, UserContext


def test_database_routing_and_test_isolation(monkeypatch):
    monkeypatch.setattr(settings, "rag_backend", "milvus")
    assert settings.app_env == "test"
    assert settings.rag_database == "crossborder_erp_test"
    engine = HybridRAGEngine()
    assert engine.search("可用库存")["rag_backend"] == "local"
    monkeypatch.setattr(settings, "app_env", "demo")
    monkeypatch.setattr(settings, "database_target", "demo")
    assert settings.rag_database == "crossborder_erp_demo"
    monkeypatch.setattr(settings, "database_target", "configured")
    assert settings.rag_database == "crossborder_erp"


def test_glossary_with_cited_definition():
    terms = "ERP OMS WMS CRM SKU SPU MSKU FNSKU ASIN MOQ UPC EAN QC RMA FBA FBM PO SO DO DLV IB RET PR OR ACOS ROAS TACOS CPC CTR CVR ODR COGS AR AP API CSV BI AI ID URL"
    for term in terms.split():
        res = hybrid_rag.search(f"{term} 是什么？", top_k=1)
        assert res["retrieval_mode"] == "glossary", term
        hit = res["hits"][0]
        assert hit["snippet"].startswith(f"| {term} |")
        assert hit["source_file"] == "业务名词.md"
        assert hit["snippet"] in next(c.content for c in hybrid_rag.chunks if c.chunk_id == hit["chunk_id"])
    assert not hybrid_rag.search("火星出差差旅报销标准")["found"]
    assert not hybrid_rag.search("采购部的年假有几天？")["found"]
    assert not hybrid_rag.search("？")["found"]


def test_snapshot_tracks_content_and_model(monkeypatch):
    hybrid_rag.ensure_indexed()
    c = hybrid_rag.chunks[0]
    name = collection_name([c])
    assert name == collection_name([c])
    assert name != collection_name([replace(c, content="new document")])
    monkeypatch.setattr(settings, "bge_model_path", "alternate")
    assert name != collection_name([c])
    monkeypatch.setattr(settings, "bge_model_revision", "replacement-weights-r2")
    assert name != collection_name([c])


def test_milvus_result_uses_named_primary_key():
    index = MilvusIndex.__new__(MilvusIndex)
    index.name = "knowledge"
    index.rows = {"业务名词.md#C001": 0}
    index.client = SimpleNamespace(search=lambda *args, **kwargs: [[
        {"chunk_id": "业务名词.md#C001", "distance": 0.91, "entity": {}}
    ]])
    index.encoder = SimpleNamespace(query=lambda text: [0.0] * 1024)
    assert index.search("商品", 4) == {0: 0.91}


def test_policy_filter_uses_heading_and_skips_unrelated_semantic_winner(monkeypatch):
    engine = HybridRAGEngine()
    engine._prepare([
        replace(hybrid_rag.chunks[0], chunk_id="unrelated", heading="员工管理", content="员工资料维护。"),
        replace(hybrid_rag.chunks[0], chunk_id="annual-leave", heading="年假制度", content="工作满一年可享受五天带薪假期。"),
    ])
    monkeypatch.setattr(engine, "_use_milvus", lambda: True)
    engine._index = SimpleNamespace(
        search=lambda query, limit: {0: 0.86, 1: 0.82},
        client=SimpleNamespace(close=lambda: None),
    )

    result = engine.search("年假有几天？", top_k=2)

    assert result["found"]
    assert result["hits"][0]["chunk_id"] == "annual-leave"
    assert "五天" in result["hits"][0]["snippet"]


def test_retrieval_edge_cases(monkeypatch):
    engine = HybridRAGEngine()
    engine._prepare([
        DocChunk("leave", "policy.md", "年假制度", "年假每年五天。", _tokenize_mixed("年假制度 年假每年五天。")),
        DocChunk("request", "policy.md", "请假流程", "请假需提前提交申请。", _tokenize_mixed("请假流程 请假需提前提交申请。")),
    ])
    assert engine.search("年假和请假有什么规定？", top_k=2)["found"]
    assert not engine.search("仓库的卖家联系方式是什么？", top_k=1)["found"]
    assert not engine.search("年假", top_k=0)["found"]
    assert engine.search("年假", top_k=-1)["found"] is False


def test_semantic_only_hit_and_outage(monkeypatch):
    engine = HybridRAGEngine()
    monkeypatch.setattr(engine, "_use_milvus", lambda: True)
    index = SimpleNamespace(search=lambda query, limit: {0: 0.88}, client=SimpleNamespace(close=lambda: None))
    engine._index = index
    res = engine.search("zzzzunknown")
    assert res["hits"][0]["vector_score"] == 0.88
    assert res["rag_backend"] == "milvus"
    assert engine.status() == "milvus"
    assert not engine.search("财务部差旅报销流程")["found"]
    assert not engine.search("员工停车补贴每月多少钱?")["found"]
    index.search = lambda query, limit: {0: 0.50}
    assert not engine.search("zzzzunknown")["found"]
    assert not engine.search("员工交通补贴标准是什么?")["found"]

    def unavailable(*args):
        raise TimeoutError()

    index.search = unavailable
    res = engine.search("贡献利润")
    assert res["found"] and res["rag_backend"] == "fallback"
    assert engine.status() == "fallback"
    assert not engine.search("公司差旅报销标准是什么？")["found"]


@pytest.mark.parametrize("question,expected", [
    ("ACOS 是什么？", "knowledge_rag"),
    ("贡献利润怎么算？", "knowledge_rag"),
    ("退货流程是什么？", "knowledge_rag"),
    ("ACOS 近7天是多少？", "erp_cross_domain"),
    ("SKU-A100 近期库存是多少？", "erp_cross_domain"),
    ("美国站广告表现是什么水平？", "erp_cross_domain"),
])
def test_copilot_intent(question, expected):
    user = UserContext("test", "admin", "管理员", "admin", (), (), allowed_modules=MODULES)
    stream = build_copilot_graph(None, user).stream({"question": question}, stream_mode="updates")
    try:
        assert next(stream)["classify_intent"]["intent"] == expected
    finally:
        stream.close()
