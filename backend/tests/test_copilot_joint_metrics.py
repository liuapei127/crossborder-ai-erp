"""Third-stage cases use isolated MySQL rows and the actual role-filtered local manuals."""
from datetime import date, timedelta

import pytest
from sqlalchemy import delete, select

from app.ai import memory
from app.ai.graphs import copilot_graph as graph
from app.core.database import SessionLocal
from app.models.entities import AdCampaign, AdDailyFact, AIActionDraft, FinancialTransaction as Tx
from tests.copilot_cases import ADMIN, CASES, ask, client

ADS = {"X-Demo-User": "u-us-ads"}
FINANCE = {"X-Demo-User": "u-finance"}
US, UK = "store-amz-us", "store-amz-uk"
END = date(2026, 12, 11)


def ad(db, cid, spend, sales, window="7d_click", currency="USD", day=END, sid=US):
    db.add(AdDailyFact(id=f"case-{cid}-{currency}-{window}", store_id=sid, sku_id="sku-a100",
                       campaign_id=cid, fact_date=day, spend=spend, attributed_sales=sales,
                       attribution_window=window, currency=currency))


def prepare_ads(*, grouped=False, extra=False):
    with SessionLocal() as db:
        db.execute(delete(AdDailyFact).where(AdDailyFact.sku_id == "sku-a100"))
        ad(db, "cmp-a100", 10 if grouped else 50, 100 if grouped else 200)
        if grouped:
            ad(db, "cmp-sb-100", 90, 300)
        db.add(AdCampaign(id="case-uk", store_id=UK, sku_id="sku-a100", campaign_name="other",
                          daily_budget=10, currency="GBP"))
        db.flush()
        ad(db, "case-uk", 999, 111, currency="GBP", sid=UK, day=END + timedelta(days=1))
        if extra:
            ad(db, "cmp-a100", 50, 100, "14d_click")
            ad(db, "cmp-a100", 5, 0, currency="EUR")
        db.commit()


def prepare_profit(*, previous=True):
    with SessionLocal() as db:
        db.execute(delete(Tx).where(Tx.sku_id == "sku-a100"))
        for sid, cur, end in [(US, "USD", END), (UK, "GBP", END + timedelta(days=1))]:
            for i in range(14 if previous else 7):
                revenue = 999 if sid == UK else 10 if i % 7 else 40 if i >= 7 else 0
                for kind, amount in (("revenue", revenue), ("cogs", 0), ("platform_fee", 0)):
                    db.add(Tx(id=f"case-{sid}-{i}-{kind}", store_id=sid, currency=cur, sku_id="sku-a100",
                              txn_date=end - timedelta(days=i), txn_type=kind, amount=amount,
                              ref_type="order", ref_id=f"{sid}-{i}"))
        db.commit()


def chat(client, q, headers=ADS, **opts):
    response = client.post("/api/ai/chat", headers=headers, json={"question": q, **opts})
    assert response.status_code == 200, response.text
    return response.json()


def forbidden(*args, **kwargs):
    pytest.fail("unexpected model, tool or search call")


@pytest.mark.parametrize("case", ["J04", "F04"])
def test_budget_review_is_read_only_and_local(client, monkeypatch, case):
    prepare_ads()
    monkeypatch.setattr(graph, "invoke_qwen_text", forbidden)
    with SessionLocal() as db:
        before = db.get(AdCampaign, "cmp-a100").daily_budget
        drafts = set(db.scalars(select(AIActionDraft.id)))
    answer = ask(client, case, ADS, session="ads")
    text = answer["summary"]
    for value in ("25%", "USD", "7d_click", "2026-12-05 ~ 2026-12-11", "草稿", "不能修改预算", "建议值"):
        assert value in text
    assert "GBP" not in str(answer) and "999" not in text
    assert all(f"[{e['evidence_id']}]" in text for e in answer["evidence"])
    assert "建议值" not in str(memory.get_session_history("u-us-ads", "ads_specialist", "ads"))
    assert "建议值" not in client.get("/api/ai/chat/sessions/ads", headers=ADS).text
    with SessionLocal() as db:
        assert db.get(AdCampaign, "cmp-a100").daily_budget == before
        assert set(db.scalars(select(AIActionDraft.id))) == drafts


def test_aggregate_ratio_is_not_mean_and_followup_refreshes(client, monkeypatch):
    prepare_ads(grouped=True)
    monkeypatch.setattr(graph, "invoke_qwen_text", forbidden)
    first = ask(client, "J05", FINANCE, session="weighted", endpoint="/api/ai/scenarios/global_copilot")
    assert "花费 100.00" in first["summary"] and "归因销售额 400.00" in first["summary"]
    assert "25%" in first["summary"] and "20%" not in first["summary"] and "GBP" not in str(first)
    assert first["data_as_of"] == str(END)
    with SessionLocal() as db:
        db.get(AdDailyFact, "case-cmp-a100-USD-7d_click").spend = 30
        db.commit()
    follow = chat(client, "那近3天呢？", FINANCE, session_id="weighted")
    assert follow["route"] == "joint" and "30%" in follow["summary"] and "2026-12-09" in follow["summary"]
    assert "25%" not in follow["summary"] and "GBP" not in str(follow)


def test_windows_currencies_and_zero_sales_stay_separate(client):
    prepare_ads(grouped=True, extra=True)
    body = chat(client, CASES["J05"]["question"], FINANCE)
    assert body["answer_status"] == "partial"
    rows = [e for e in body["evidence"] if e["source_type"] == "domain_tool"]
    assert len(rows) == 3
    assert {(e["currency"], e["value"]) for e in rows} == {("USD", "25%"), ("USD", "50%"), ("EUR", "不可计算")}
    assert "14d_click" in body["summary"] and "GBP" not in str(body)
    scoped = chat(client, "美国站 A100 近7天 14d_click 汇总 ROAS 多少，怎么算？", FINANCE)
    assert "2 倍" in scoped["summary"] and "7d_click" not in str(scoped)
    assert "EUR" not in str(scoped) and "SUM(attributed_sales)" in scoped["summary"]


def test_profit_uses_selected_store_closing_date_and_definitions(client, monkeypatch):
    prepare_profit()
    monkeypatch.setattr(graph, "invoke_qwen_text", forbidden)
    body = ask(client, "J06", FINANCE, session="profit")
    assert body["data_as_of"] == str(END)
    for phrase in ("60.00 USD", "100.00 USD", "下降 40.00 USD", "2026-11-28 ~ 2026-12-04",
                   "未计入", "头程物流费", "长期仓储费", "管理与人工费", "税费"):
        assert phrase in body["summary"]
    assert "GBP" not in str(body) and "2026-12-12" not in str(body)
    assert not body["profit_analysis"] and not body["recommendations"]


def test_campaign_constraints_do_not_blend_in_other_activities(client):
    prepare_ads(grouped=True)
    for selector in ("cmp-sb-100", "SB"):
        body = chat(client, f"美国站 A100 {selector} 近 7 天汇总 ACOS 多少，怎么算？")
        assert body["answer_status"] == "answered" and "30%" in body["summary"]
        assert "cmp-sb-100" in body["summary"] and "cmp-a100" not in body["summary"]
    invalid = chat(client, "美国站 A100 cmp-no-such-id 近7天汇总 ACOS 多少，怎么算？")
    assert invalid["answer_status"] == ("partial" if invalid["evidence"] else "refused")
    assert "没有可核实的ACOS记录" in invalid["summary"]
    assert not any(e["source_type"] == "domain_tool" for e in invalid["evidence"])


def test_missing_profit_period_never_appears_as_zero(client):
    prepare_profit(previous=False)
    body = chat(client, CASES["J06"]["question"], FINANCE)
    assert body["answer_status"] == "partial" and "上期无入账记录" in body["summary"]
    assert "上升" not in body["summary"] and "下降" not in body["summary"]


def test_scope_conflicts_and_permissions_stop_before_either_source(client, monkeypatch):
    monkeypatch.setattr(graph, "search_library", forbidden)
    monkeypatch.setattr(graph.tool_registry, "invoke", forbidden)
    monkeypatch.setattr(graph, "invoke_qwen_text", forbidden)
    for question, opts in (
        (CASES["J05"]["question"], {"store_id": UK}),
        (CASES["J06"]["question"], {"sales_window_days": 3}),
        ("美国站 A100 近90天汇总 ACOS 多少，怎么算？", {}),
        ("美国站 A100 近7天 ACOS 和利润多少，按什么口径？", {}),
        ("美国站 A100 近7天 ACOS 多少，按什么口径？", {"warehouse_id": "wh-fba-us"}),
        ("英国站 A100 近7天贡献利润多少，按什么口径？", {}),
    ):
        assert chat(client, question, ADMIN, **opts)["route"] == "clarify"
    assert chat(client, CASES["J06"]["question"])["answer_status"] == "denied"
    assert chat(client, CASES["J06"]["question"], {"X-Demo-User": "u-buyer"})["answer_status"] == "denied"
    ask(client, "P02", ADS)
    assert client.post("/api/ai/scenarios/global_copilot", headers=ADS, json={
        "question": CASES["J05"]["question"], "extra": {"sales_window_days": 10}}).status_code == 400


def test_no_assumed_threshold_and_no_cross_store_tool_rows(client, monkeypatch):
    real = graph.tool_registry.invoke

    def invoke(name, **kwargs):
        assert kwargs["store_id"] == US and kwargs["days"] == 7
        result = real(name, **kwargs)
        result["items"] = [dict(row, store_id=UK, currency="GBP") for row in result["items"]]
        return result

    body = chat(client, "美国站 A100 近7天 ACOS 多少，公司正式批准的目标 ACOS 是多少？")
    assert body["answer_status"] == "partial" and "广告目标" in str(body["missing_items"])
    monkeypatch.setattr(graph.tool_registry, "invoke", invoke)
    body = chat(client, CASES["J04"]["question"])
    assert "GBP" not in str(body) and body["answer_status"] == "partial"
    assert all(e["source_type"] == "rag_document" for e in body["evidence"])


def test_budget_policy_and_submission_language_uses_scoped_report(client, monkeypatch):
    prepare_ads(grouped=True)
    monkeypatch.setattr(graph, "invoke_qwen_text", forbidden)
    for hint in ("按规则能直接改预算吗", "预算送审需要提供什么", "预算报批要准备什么"):
        result = chat(client, f"美国站 A100 近 2 天整体 ACOS 多少，{hint}？")
        assert result["route"] == "joint" and result["answer_status"] == "answered"
        assert "25%" in result["summary"] and "2026-12-10 ~ 2026-12-11" in result["summary"]
        assert "不得直接改写" in result["summary"] and "建议值" in result["summary"]
        assert not result["draft_ref"]
