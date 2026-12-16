"""Cross-scenario checks on the shared AI gateway, Copilot and approval services."""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AdDailyFact, AdKeywordFact, AIActionDraft, AIAnalysis
from app.seed import US, UK

client = TestClient(app)
AD = "/api/sales-ads/ads"


@pytest.fixture(autouse=True)
def isolated(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "dashscope_api_key", "")


def post(path, body, actor="u-admin", status=200):
    res = client.post(path, headers={"X-Demo-User": actor}, json=body)
    assert res.status_code == status, res.text[:500]
    return res.json()


def scenario(key, **params):
    return post(f"/api/ai/scenarios/{key}", params)


def test_shared_gateway_preserves_each_contract_and_read_only_mode():
    scope = dict(store_id=US, sku_code="SKU-A100")
    sales = scenario("sales_anomaly", **scope)
    ad = scenario("ad_diagnosis", **scope, extra={"ad_type": "SP", "analysis_mode": "quick"})
    quality = scenario("return_insights", **scope, extra={"days": 7, "mode": "rules"})
    profit = scenario("profit_attribution", **scope)
    purchase = scenario("smart_replenishment", **scope, mode="diagnose")
    assert sales["evidence"][0]["value"]["total"]["current"] == 37
    assert ad["ad_analysis"]["campaigns"][0]["campaign_id"] == "cmp-a100"
    assert quality["agent_id"] == "Agent 09" and "独立订单" in quality["summary"]
    assert profit["profit_analysis"] and purchase["decision"]["plan_hash"]
    results = [sales, ad, quality, profit, purchase]
    assert all(not r["draft_ref"] for r in results)
    ids = {r["trace_id"] for r in results}
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AIActionDraft)) == 0
        saved = db.scalars(select(AIAnalysis).where(AIAnalysis.trace_id.in_(ids))).all()
        assert len(saved) == len(results)
        for row in saved:
            assert json.loads(row.response_json)["scenario"] == row.scenario


def test_copilot_keeps_selected_store_for_returns():
    result = post("/api/ai/chat", {"question": "英国站退货原因分布如何？", "store_id": UK})
    evidence = next(e for e in result["evidence"] if e["source_id"] == "get_return_insights")
    assert evidence["unit"] == "共 0 单" and "size_mismatch" not in evidence["value"]


def test_sb_analysis_cannot_recommend_sp_keywords():
    result = scenario("ad_diagnosis", store_id=US, extra={"ad_type": "SB", "analysis_mode": "quick"})
    analysis = result["ad_analysis"]
    assert {c["campaign_id"] for c in analysis["campaigns"]} == {"cmp-sb-100"}
    assert not analysis["negative_candidates"] and not analysis["protected_keywords"]
    assert "metal bathroom shelf" not in json.dumps(result)


def test_approval_rechecks_search_term_type_and_preserves_whole_batch():
    draft = post(f"{AD}/keywords/negative-draft", {"keyword_ids": ["kw-1", "kw-2"]}, "u-us-ads")
    with SessionLocal() as db:
        db.get(AdKeywordFact, "kw-2").term_type = "keyword"
        db.commit()
    post(f"/api/ai/drafts/{draft['draft_id']}/approve", {"approved": True}, "u-boss", 409)
    with SessionLocal() as db:
        assert all(db.get(AdKeywordFact, k).status == "enabled" for k in ("kw-1", "kw-2"))


def test_ad_replay_must_match_creator_and_reason():
    path = f"{AD}/campaigns/cmp-a100/budget-draft"
    body = {"new_budget": 42, "request_key": "a05-budget-check", "reason": "测试"}
    post(path, body, "u-us-ads")
    post(path, body, "u-admin", 409)
    post(path, dict(body, reason="修改理由"), "u-us-ads", 409)


def test_missing_ad_report_is_not_zero_spend_or_a_live_keyword_snapshot():
    result = scenario("ad_diagnosis", store_id=US, extra={"campaign_id": "cmp-a100", "as_of": "2025-12-10"})
    analysis = result["ad_analysis"]
    assert result["answer_status"] == "partial" and not result["requires_approval"]
    assert not analysis["currency_groups"] and not analysis["negative_candidates"]
    campaign, = analysis["campaigns"]
    assert campaign["spend"] is None and campaign["attributed_sales"] is None
    assert not campaign["prefill_budget_draft"] and not campaign["prefill_negative_draft"]


def test_multi_window_evidence_and_large_mysql_audit():
    with SessionLocal() as db:
        for window in ("14d_click", "30d_click"):
            db.add(AdDailyFact(id=f"test-{window}", store_id=US, sku_id="sku-a100", campaign_id="cmp-a100",
                               fact_date=date(2026, 12, 10), attribution_window=window, currency="USD",
                               spend=63, attributed_sales=100, clicks=24, orders=3))
        db.commit()
    result = scenario("ad_diagnosis", extra={"analysis_mode": "quick"})
    campaigns = [c for c in result["ad_analysis"]["campaigns"] if c["campaign_id"] == "cmp-a100"]
    assert len(campaigns) == 3
    evidence = {e["evidence_id"]: e for e in result["evidence"]}
    for c in campaigns:
        refs = c["key_evidence_ids"]
        assert evidence[refs[0]]["scope"] == f"{US}|USD|{c['attribution_window']}"
        assert any(f["evidence_ids"] == refs and c["attribution_window"] in f["detail"]
                   for f in result["findings"])
    with SessionLocal() as db:
        row = db.scalar(select(AIAnalysis).where(AIAnalysis.trace_id == result["trace_id"]))
        assert len(row.response_json.encode()) <= 65_535
        assert "SHA-256" in row.response_json and json.loads(row.response_json)["trace_id"] == result["trace_id"]


@pytest.mark.parametrize("name", ["ad_diagnosis", "return_insights", "sales_anomaly"])
def test_extra_cannot_override_selected_store(name):
    post("/api/ai/scenarios/" + name, {"store_id": US, "extra": {"store_id": UK}}, status=422)
