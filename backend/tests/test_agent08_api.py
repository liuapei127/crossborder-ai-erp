"""Agent 08 acceptance fixtures. Live tests require explicit opt-in and never accept fallback."""
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.ai import memory
from app.ai.graphs import profit_attribution_graph as graph
from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AIActionDraft, AIAnalysis, FinancialTransaction as Tx

CASES = {case["id"]: case for case in map(json.loads, (
    Path(__file__).resolve().parents[2] / "docs/Agent08-验收样例.jsonl").read_text(encoding="utf8").splitlines())}
URL = "/api/ai/scenarios/profit_attribution"
client = TestClient(app)


@pytest.fixture(autouse=True)
def isolated_quota(monkeypatch):
    # Keep fixtures out of other test workers' Redis request windows.
    monkeypatch.setattr(settings, "redis_url", "")
    memory.reset_memory_cache()
    yield
    memory.reset_memory_cache()


def run(case):
    with SessionLocal() as db:
        if case["fixture"] == "us_refund_next_day":
            db.add(Tx(id="test-next", store_id="store-amz-us", sku_id="sku-a100", txn_date=date(2026,12,11),
                      currency="USD", txn_type="refund", amount=Decimal("29.99"), ref_type="refund", ref_id="next"))
        elif case["fixture"] == "uk_cogs_plus_25":
            db.scalar(select(Tx).where(Tx.sku_id=="sku-a400", Tx.txn_type=="cogs",
                                        Tx.txn_date==date(2026,12,10))).amount += Decimal("25")
        db.commit()
        counts = [db.scalar(select(func.count()).select_from(t)) for t in (AIActionDraft, Tx)]
    resp = client.post(URL, headers={"X-Demo-User":case["actor"]}, json=case["input"])
    expected = case["expected"]
    assert resp.status_code == expected["http"], resp.text
    if not resp.is_success:
        return
    data = resp.json()
    assert data["success"] and data["demo"] and not data["requires_approval"] and data["draft_ref"] is None
    with SessionLocal() as db:
        assert counts == [db.scalar(select(func.count()).select_from(t)) for t in (AIActionDraft, Tx)]
        trace = db.scalar(select(AIAnalysis).where(AIAnalysis.trace_id==data["trace_id"]))
        assert trace.prompt_version == "profit-v3" and "question" not in json.loads(trace.input_json)
    analysis = data["profit_analysis"]
    assert len(analysis["groups"]) == 1
    group = analysis["groups"][0]
    assert group["comparable"]
    assert sum(map(Decimal, group["effects"].values())) == Decimal(group["delta"])
    assert Decimal(group["residual"]) == 0
    for name in ("previous","current","currency","delta","effects"):
        if name in expected:
            assert group[name] == expected[name]
    for name, field in [("only_store","store_id"),("only_sku","sku_code"),("period_end","as_of")]:
        if name in expected:
            assert group[field] == expected[name]
    if "period_start" in expected:
        assert group["recent_range"].startswith(expected["period_start"])
    for forbidden in expected.get("exclude", []):
        assert forbidden not in resp.text
    if "recommendation_count" in expected:
        assert len(data["recommendations"]) == expected["recommendation_count"]
    if expected.get("no_model"):
        assert analysis["model_calls"] == 0
    if "delay_hours" in expected:
        assert any(e["metric"]=="delay_hours" and e["value"]==expected["delay_hours"] for e in data["evidence"])
    for direction,sign in [("top_negative",-1),("top_positive",1)]:
        if direction in expected:
            order = sorted(group["effects"],key=lambda k: -sign*Decimal(group["effects"][k]))
            assert order[:len(expected[direction])] == expected[direction]
    if "first_drill" in expected:
        first = analysis["details"][0]
        assert first["tool"] == expected["first_drill"]
        if "matched_spend" in expected:
            assert first["groups"][0]["spend"] == expected["matched_spend"]
            assert first["groups"][0]["acos_pct"] == float(expected["matched_acos_pct"])
            assert Decimal(first["supplemental"][0]["reported"]) == Decimal(expected["supplemental_spend"])
        else:
            assert first["refund_count"] == expected["refund_count"]
            sizes = next(g for g in first["groups"] if g["reason"]=="size_mismatch")
            assert sizes["count"] == expected["size_mismatch_count"]
            assert sizes["amount"] == expected["size_mismatch_amount"]
    return data


@pytest.mark.parametrize("case_id", CASES)
def test_acceptance(case_id, fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings,"agent08_mode","rules")
    run(CASES[case_id])


@pytest.mark.parametrize("body,http", [
    ({"sales_window_days":0},422), ({"sales_window_days":31},422),
    ({"extra":{"as_of":"not-a-date"}},422), ({"extra":{"tool":"approve"}},422),
    ({"store_id":"store-amz-uk","sku_code":"SKU-A100"},403),
    ({"sku_code":"SKU-A400","question":"分析 SKU-A100"},400),
])
def test_invalid_requests(body, http, fresh_demo_db):
    res=client.post(URL,headers={"X-Demo-User":"fin_wu"},json=body)
    assert res.status_code == http


def test_order_details_without_sales_grant(finance_without_sales):
    res = client.post(URL, headers={"X-Demo-User": "fin_wu"},
                      json={"sku_code": "SKU-A100", "question": "查询订单明细"})
    assert res.status_code == 403


def test_order_details_with_sales_grant(fresh_demo_db):
    headers = {"X-Demo-User": "fin_wu"}
    assert "sales" in client.get("/api/system/me", headers=headers).json()["allowed_modules"]
    res = client.post(URL, headers=headers, json={"sku_code": "SKU-A100", "question": "查询订单明细"})
    assert res.status_code == 200 and res.json()["success"]


@pytest.mark.skipif(os.getenv("AGENT08_LIVE") != "1", reason="opt-in real provider")
@pytest.mark.parametrize("case_id", ["A08-01","A08-08","A08-09"])
def test_live_qwen(case_id, fresh_demo_db):
    assert settings.qwen_enabled and settings.agent08_mode == "auto"
    data = run(CASES[case_id])
    a = data["profit_analysis"]
    print(json.dumps(dict(case=case_id,trace=data["trace_id"],model=data["model_used"],
                          mode=a["run_mode"],calls=a["model_calls"],actions=a["actions"],
                          citations=a["citations"],steps=[(s["node"],s["status"]) for s in data["graph_trace"]])))
    assert data["model_used"] == "qwen:" + settings.llm_model
    assert a["run_mode"]=="model" and a["stop_reason"]=="complete", data["graph_trace"]
    assert 2<=a["model_calls"]<=3 and 1<=a["rounds"]<=2 and a["citations"]
    assert data["recommendations"] and all(r["evidence_ids"] for r in data["recommendations"])
    if case_id == "A08-01":
        assert {d["tool"] for d in a["details"]} >= {graph.AD,graph.REFUND}
