"""A screening answer should expose only rows that satisfy its own predicate."""
import pytest
from fastapi.testclient import TestClient
from app.ai.copilot import filtered_metrics
from app.core.config import settings
from app.main import app


@pytest.fixture
def ask(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    client = TestClient(app)
    def read(q):
        result = client.post("/api/ai/chat", headers={"X-Demo-User": "admin"},
                             json={"question": q, "session_id": "filtered-lists"})
        assert result.status_code == 200, result.text[:120]
        return result.json()
    return read


def test_sales_directions_and_missing_data(ask, monkeypatch):
    def data(*args, **kwargs):
        return dict(date_range="2026-12-04 ~ 2026-12-10", items=[
            dict(store_id="store-amz-us", sku_code=f"SKU-A{i}00", recent_7d_qty=now,
                 prev_7d_qty=old, incomplete=now is None)
            for i, (now, old) in enumerate([(2, 8), (5, 5), (4, 1), (None, 5)], 1)])
    original = filtered_metrics.tool_registry.invoke
    monkeypatch.setattr(filtered_metrics.tool_registry, "invoke",
                        lambda name, **kw: data() if name == "get_sku_sales_metrics" else original(name, **kw))
    for text, sku in [("下降", "SKU-A100"), ("增长", "SKU-A300")]:
        result = ask(f"哪些商品销量{text}了？")
        assert result["answer_status"] == "partial"
        assert [r["ref_id"] for r in result["record_list"]["items"]] == [sku]
        assert "SKU-A200" not in result["summary"] and "SKU-A400" not in str(result["evidence"])


def test_no_ad_profit_proxy_or_unrelated_campaigns(ask):
    answer = ask("哪些广告活动亏损了？")
    assert not answer["record_list"] and "无法判定" in answer["summary"]
    terms = ask("哪些广告搜索词花了钱没出单？")
    assert terms["record_list"]
    assert all(r["tab"] == "keywords" and "0 单" in r["detail"] for r in terms["record_list"]["items"])


def test_status_specific_records(ask):
    for question, label in [("哪些销售订单已发货？", "已发货"), ("哪些订单还没发货？", "待发货")]:
        result = ask(question)
        assert result["record_list"]
        assert all(label in row["detail"] for row in result["record_list"]["items"])
    for question, label in [("哪些采购单已收齐？", "已收齐"), ("哪些采购单逾期了？", "已过预计日"),
                            ("哪些退款单已驳回？", "已驳回"), ("哪些退货单已质检？", "已质检")]:
        result = ask(question)
        assert result["answer_status"] == "answered"
        assert all(label in row["detail"] for row in (result["record_list"] or {}).get("items", []))


def test_profit_and_aggregate_ads_criteria():
    test = filtered_metrics.matches
    assert test("profit", "loss", dict(comparable=True, contribution_profit=-1, prev_contribution_profit=-3))
    assert not test("profit", "loss", dict(comparable=True, contribution_profit=1, prev_contribution_profit=7))
    assert test("profit", "down", dict(comparable=False)) is None
    assert test("ads", "up", dict(acos_pct=12, prev_acos_pct=8))
    assert not test("ads", "campaigns", dict(spend=0, orders=0))
    assert test("ads", "campaigns", dict(spend=10, orders=0))


def test_orders_followup_never_expands_the_list(ask):
    initial = ask("哪些订单还没发货？")
    assert initial["record_list"]["items"]
    result = ask("这些订单中哪些已发货？")
    assert result["answer_status"] == "answered" and not result["record_list"]
    assert "0 单" in result["summary"]
    assert any(step["node"] == "resolve_records" for step in result["graph_trace"])
