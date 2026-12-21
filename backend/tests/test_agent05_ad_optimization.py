"""Comprehensive test suite for Agent 05 (Autonomous Ad Optimization & Approval).

Covers:
- Demo question & reproducible 520 USD / 1132 USD = 45.94% ACOS verification (non-hardcoded)
- Break-even ACOS (pre-ad contribution profit = booked profit + ad spend, never post-ad profit)
- High ACOS but profitable scenario
- Profit hidden for ads_specialist (zero leakage) & explicit RBAC / store / SKU / module denial (403)
- Budget not binding (low utilization) & budget-delta-is-not-saved-money guard
- Zero attributed sales (zero denominator -> None, never 0%)
- 9 vs 10 clicks small-sample protection boundary, search_term-only guard, already negated guard
- Cross-currency (USD/GBP) and cross-attribution-window (7d_click/14d_click) strict separation
- Stale inventory detection & historical stockout vs current stock risk separation
- Concurrent/stale budget modification (409), request_key idempotency & conflict (409), pre-approval immutability
- Post-approval review (observing <3 days vs comparable >=3 days + causality caveat)
- LangGraph + Qwen autonomous tool planning, invalid tool/citation rejection, timeout fallback, quick rules mode
- Agent 04 backward compatibility
- Optional live real-Qwen verification (enabled when AGENT05_LIVE=1 and DASHSCOPE_API_KEY configured)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.ai.agents.sales_ads.ad_optimization import profit_stock
from app.ai.agents.sales_ads.ad_optimization.contracts import PlannerDecision
from app.ai.agents.sales_ads.ad_optimization.render import _decision_summary
from app.ai.graphs import ad_optimization_graph as graph_mod
from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import (
    AIActionDraft,
    AdCampaign,
    AdDailyFact,
    AdKeywordFact,
    AuditLog,
    FinancialTransaction,
    InventoryBalance,
    SalesOrder,
    SalesOrderItem,
)

pytestmark = pytest.mark.usefixtures("fresh_demo_db")

client = TestClient(app)
US, UK = "store-amz-us", "store-amz-uk"
ADMIN, ADS, BOSS, OPS = "u-admin", "u-us-ads", "u-boss", "u-us-ops"


def post_ai(scenario: str, user: str, payload: dict, expected: int = 200) -> dict:
    r = client.post(f"/api/ai/scenarios/{scenario}", headers={"X-Demo-User": user}, json=payload)
    assert r.status_code == expected, f"{r.status_code} != {expected}: {r.text}"
    return r.json()


def post_ads(path: str, user: str, payload: dict, expected: int = 200) -> dict:
    r = client.post(f"/api/sales-ads/{path}", headers={"X-Demo-User": user}, json=payload)
    assert r.status_code == expected, f"{r.status_code} != {expected}: {r.text}"
    return r.json()


def get_ads(path: str, user: str, expected: int = 200) -> dict:
    r = client.get(f"/api/sales-ads/{path}", headers={"X-Demo-User": user})
    assert r.status_code == expected, f"{r.status_code} != {expected}: {r.text}"
    return r.json()


def test_demo_question_520_over_1132_acos_and_a100_stockout_readonly():
    """Verify 520 USD / 1132 USD = 45.94%, A100 break-even ACOS, stockout block, and read-only safety."""
    res = post_ai(
        "ad_diagnosis",
        ADMIN,
        {
            "store_id": US,
            "sales_window_days": 7,
            "question": "美国站哪些活动浪费预算？如果 A100 快断货还该加投吗？",
            "extra": {"ad_type": "SP", "analysis_mode": "quick"},
        },
    )
    assert res["demo"] is True
    assert res["scenario"] == "ad_diagnosis"
    assert res["agent_id"] == "Agent 05"
    assert res["draft_ref"] is None

    analysis = res["ad_analysis"]
    assert analysis["profit_visibility"] == "visible"
    assert analysis["inventory_visibility"] == "visible"

    groups = analysis["currency_groups"]
    assert len(groups) == 1
    g = groups[0]
    assert g["store_id"] == US and g["currency"] == "USD" and g["attribution_window"] == "7d_click"
    assert g["spend"] == 520.0
    assert g["attributed_sales"] == 1132.0
    assert g["acos_pct"] == 45.94
    assert g["roas"] == 2.18

    camps = {c["campaign_id"]: c for c in analysis["campaigns"]}
    a100 = camps["cmp-a100"]
    assert len(res["summary"]) <= 80 and "\n" not in res["summary"]
    assert "SKU-A100" in res["summary"] and "下调" in res["summary"]
    assert "45.94" not in res["summary"] and "1132" not in res["summary"]
    assert analysis["run_meta"]["prompt_version"] == "ad-opt-v3"
    assert _decision_summary(analysis["campaigns"], "花费 9999 USD，ACOS 99%") == res["summary"].removeprefix("【演示数据】")
    assert "补齐" in _decision_summary([], "")
    assert a100["waste_rank"] == 1
    assert a100["spend"] == 392.0 and a100["attributed_sales"] == 616.0 and a100["acos_pct"] == 63.64
    assert a100["inventory"]["current_stock_risk"] == "critical"
    assert a100["inventory"]["fba_cover_days"] < 7
    assert a100["inventory"]["allow_scale_up"] is False
    scale_opt = next(a for a in a100["alternatives"] if a["action_type"] == "scale_up")
    assert scale_opt["feasibility"] == "blocked"

    # Break-even ACOS must add back ad spend (452.85 / 1109.63 = 40.81%), NOT use post-ad profit (60.85)!
    be = a100["break_even"]
    assert be["status"] == "estimated"
    assert be["booked_ad_spend"] == 392.0
    assert abs(be["pre_ad_contribution_profit"] - (be["booked_contribution_profit"] + be["booked_ad_spend"])) < 0.02
    assert be["break_even_acos_pct"] == 40.81
    assert be["profitable_under_pre_ad"] is False
    assert be["excluded_costs"]

    # Analysis MUST NOT write to DB or auto-create any draft
    with SessionLocal() as db:
        assert db.scalar(select(func.count(AIActionDraft.id))) == 0
        assert float(db.get(AdCampaign, "cmp-a100").daily_budget) == 65.0


def test_high_acos_but_profitable_does_not_slash_or_stop():
    """High ACOS (>40%) that is still below break-even ACOS with healthy stock must NOT blindly cut budget."""
    with SessionLocal() as db:
        # Make SKU-A300 recent 7d SP spend = 220, sales = 516 -> ACOS = 42.64%
        # Meanwhile SKU-A300 revenue = 42 * 16.99 = 713.58, COGS = 42 * 5.10 = 214.20, platform_fee ~ 107.03, refund = 0
        # Pre-ad contribution profit = 713.58 - 214.20 - 107.03 = 392.35 => break-even ACOS = 54.98% > 42.64%!
        for fact in db.scalars(
            select(AdDailyFact).where(
                AdDailyFact.campaign_id == "cmp-a300",
                AdDailyFact.fact_date >= date(2026, 12, 4),
            )
        ):
            fact.spend = Decimal("31.43")
            fact.attributed_sales = Decimal("73.71")
        # Ensure healthy stock (> 20 days)
        bal = db.get(InventoryBalance, "inv-a300-fba")
        bal.on_hand = 200
        bal.reserved = 0
        db.commit()

    res = post_ai(
        "ad_diagnosis",
        ADMIN,
        {
            "store_id": US,
            "sku_code": "SKU-A300",
            "extra": {"campaign_id": "cmp-a300", "analysis_mode": "quick"},
        },
    )
    c = res["ad_analysis"]["campaigns"][0]
    assert c["acos_pct"] > 40.0
    assert c["break_even"]["status"] == "estimated"
    assert c["break_even"]["break_even_acos_pct"] > c["acos_pct"]
    assert c["break_even"]["profitable_under_pre_ad"] is True
    assert c["recommended_action"] == "maintain"
    assert any("低于盈亏平衡" in x for x in next(a for a in c["alternatives"] if a["action_type"] == "decrease_budget")["counter_arguments"])


def test_profit_hidden_for_ads_specialist_and_rbac_denials():
    """Ads specialist must never see cost/profit/break-even numbers; explicit unauthorized scopes return 403."""
    res = post_ai(
        "ad_diagnosis",
        ADS,
        {"store_id": US, "extra": {"analysis_mode": "quick"}},
    )
    analysis = res["ad_analysis"]
    assert analysis["profit_visibility"] == "restricted"
    assert "inspect_ad_profit_breakeven" not in analysis["run_meta"]["tools_called"]
    for c in analysis["campaigns"]:
        be = c["break_even"]
        assert be["visibility"] == "restricted"
        assert be["status"] == "restricted"
        for hidden_key in (
            "revenue",
            "cogs",
            "platform_fee",
            "refund",
            "booked_ad_spend",
            "booked_contribution_profit",
            "pre_ad_contribution_profit",
            "break_even_acos_pct",
        ):
            assert be[hidden_key] is None
    raw = json.dumps(res, ensure_ascii=False)
    assert "40.81" not in raw and "452.85" not in raw and "340.40" not in raw
    assert "GBP" not in raw and "SKU-A400" not in raw

    # Explicit unauthorized store / SKU / currency / module requests MUST fail with 403
    post_ai("ad_diagnosis", ADS, {"store_id": UK}, expected=403)
    post_ai("ad_diagnosis", ADS, {"question": "英国站广告活动表现怎么样？"}, expected=403)
    post_ai("ad_diagnosis", ADS, {"question": "SKU-A400 广告 ACOS 是多少？"}, expected=403)
    post_ai("ad_diagnosis", "u-warehouse", {"store_id": US}, expected=403)
    post_ai("ad_diagnosis", "u-buyer", {"store_id": US}, expected=403)


def test_low_budget_utilization_and_zero_attributed_sales():
    """Spend well below budget cap flags not_meaningful; zero attributed sales sets ACOS=None (never 0%)."""
    with SessionLocal() as db:
        camp = AdCampaign(
            id="cmp-zero-sales",
            store_id=US,
            sku_id="sku-a200",
            ad_type="SP",
            campaign_name="SP-US-ZeroSales-Test",
            daily_budget=Decimal("100.00"),
            currency="USD",
            status="enabled",
        )
        db.add(camp)
        for i in range(7):
            db.add(
                AdDailyFact(
                    id=f"ad-zs-{i}",
                    store_id=US,
                    sku_id="sku-a200",
                    campaign_id="cmp-zero-sales",
                    fact_date=date(2026, 12, 4) + timedelta(days=i),
                    spend=Decimal("10.00"),
                    attributed_sales=Decimal("0.00"),
                    clicks=12,
                    orders=0,
                    currency="USD",
                    attribution_window="7d_click",
                )
            )
        db.commit()

    res = post_ai(
        "ad_diagnosis",
        ADMIN,
        {"store_id": US, "extra": {"campaign_id": "cmp-zero-sales", "analysis_mode": "quick"}},
    )
    c = res["ad_analysis"]["campaigns"][0]
    assert c["spend"] == 70.0 and c["attributed_sales"] == 0.0
    assert c["acos_pct"] is None  # NEVER 0!
    assert c["roas"] == 0.0
    assert c["budget_utilization_pct"] == 10.0
    assert c["budget_binding"] is False
    assert any("分母为零" in n for n in c["zero_denominator_notes"])
    dec_opt = next(a for a in c["alternatives"] if a["action_type"] == "decrease_budget")
    assert dec_opt["feasibility"] == "not_meaningful"
    assert "预算差额" in "；".join(res["limitations"])
    # Campaign status must NEVER be auto-paused
    with SessionLocal() as db:
        assert db.get(AdCampaign, "cmp-zero-sales").status == "enabled"


def test_keyword_9_vs_10_clicks_boundary_and_term_type_guards():
    """9 clicks protected; 10 clicks eligible; non-search_term keyword excluded & blocked; negated excluded."""
    with SessionLocal() as db:
        db.add_all(
            [
                AdKeywordFact(
                    id="kw-edge-9",
                    campaign_id="cmp-a100",
                    store_id=US,
                    sku_id="sku-a100",
                    term_type="search_term",
                    keyword_text="cheap plastic tray",
                    match_type="search_term",
                    bid=Decimal("5.00"),
                    clicks=9,
                    spend=Decimal("45.00"),
                    orders=0,
                    attributed_sales=Decimal("0.00"),
                    currency="USD",
                    status="enabled",
                ),
                AdKeywordFact(
                    id="kw-edge-10",
                    campaign_id="cmp-a100",
                    store_id=US,
                    sku_id="sku-a100",
                    term_type="search_term",
                    keyword_text="free desktop mockup",
                    match_type="search_term",
                    bid=Decimal("4.50"),
                    clicks=10,
                    spend=Decimal("45.00"),
                    orders=0,
                    attributed_sales=Decimal("0.00"),
                    currency="USD",
                    status="enabled",
                ),
                AdKeywordFact(
                    id="kw-target-only",
                    campaign_id="cmp-a100",
                    store_id=US,
                    sku_id="sku-a100",
                    term_type="keyword",
                    keyword_text="desk shelf metal",
                    match_type="exact",
                    bid=Decimal("3.00"),
                    clicks=15,
                    spend=Decimal("45.00"),
                    orders=0,
                    attributed_sales=Decimal("0.00"),
                    currency="USD",
                    status="enabled",
                ),
                AdKeywordFact(
                    id="kw-already-neg",
                    campaign_id="cmp-a100",
                    store_id=US,
                    sku_id="sku-a100",
                    term_type="search_term",
                    keyword_text="already negated term",
                    match_type="search_term",
                    bid=Decimal("3.00"),
                    clicks=20,
                    spend=Decimal("60.00"),
                    orders=0,
                    attributed_sales=Decimal("0.00"),
                    currency="USD",
                    status="negated",
                ),
            ]
        )
        db.commit()

    res = post_ai("ad_diagnosis", ADS, {"store_id": US, "extra": {"analysis_mode": "quick"}})
    analysis = res["ad_analysis"]
    cand_ids = {k["keyword_id"] for k in analysis["negative_candidates"]}
    prot_ids = {k["keyword_id"] for k in analysis["protected_keywords"]}

    assert "kw-edge-10" in cand_ids
    assert "kw-edge-9" in prot_ids and "kw-edge-9" not in cand_ids
    assert "kw-target-only" not in cand_ids
    assert "kw-already-neg" not in cand_ids

    # API guards enforce the same boundaries
    post_ads("ads/keywords/negative-draft", ADS, {"keyword_ids": ["kw-edge-9"]}, expected=400)
    post_ads("ads/keywords/negative-draft", ADS, {"keyword_ids": ["kw-target-only"]}, expected=400)
    post_ads("ads/keywords/negative-draft", ADS, {"keyword_ids": ["kw-already-neg"]}, expected=409)
    ok = post_ads(
        "ads/keywords/negative-draft",
        ADS,
        {"keyword_ids": ["kw-edge-10"], "request_key": "neg-edge-10-key"},
        expected=200,
    )
    assert ok["idempotent_replay"] is False
    replay = post_ads(
        "ads/keywords/negative-draft",
        ADS,
        {"keyword_ids": ["kw-edge-10"], "request_key": "neg-edge-10-key"},
        expected=200,
    )
    assert replay["idempotent_replay"] is True and replay["draft_id"] == ok["draft_id"]


def test_cross_currency_and_cross_window_separation():
    """USD vs GBP and 7d_click vs 14d_click must remain strictly separated."""
    with SessionLocal() as db:
        db.add(
            AdDailyFact(
                id="ad-win14-us",
                store_id=US,
                sku_id="sku-a100",
                campaign_id="cmp-a100",
                fact_date=date(2026, 12, 10),
                spend=Decimal("40.00"),
                attributed_sales=Decimal("100.00"),
                clicks=20,
                orders=3,
                currency="USD",
                attribution_window="14d_click",
            )
        )
        db.commit()

    res = post_ai("ad_diagnosis", ADMIN, {"extra": {"ad_type": "SP", "analysis_mode": "quick"}})
    groups = {(g["store_id"], g["currency"], g["attribution_window"]): g for g in res["ad_analysis"]["currency_groups"]}
    assert (US, "USD", "7d_click") in groups
    assert (US, "USD", "14d_click") in groups
    assert (UK, "GBP", "7d_click") in groups
    assert groups[(US, "USD", "7d_click")]["spend"] == 520.0
    assert groups[(US, "USD", "14d_click")]["spend"] == 40.0
    assert groups[(US, "USD", "14d_click")]["acos_pct"] == 40.0
    assert groups[(UK, "GBP", "7d_click")]["spend"] == 98.0
    notes = "；".join(res["ad_analysis"]["data_freshness_notes"])
    assert "多个币种" in notes and "多个归因窗口" in notes


def test_fixed_demo_inventory_clock_and_low_stock_block():
    # The MySQL demo was installed on Dec 14 but replays the Dec 11 inventory day.
    updated = datetime(2026, 12, 14, 4, 13, 53)
    with SessionLocal() as db:
        db.get(InventoryBalance, "inv-a100-fba").updated_at = updated
        db.commit()
    with patch.object(profit_stock, "datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2027, 1, 10, tzinfo=timezone.utc)
        response = post_ai("ad_diagnosis", ADMIN, {
            "store_id": US, "sku_code": "SKU-A100", "extra": {"analysis_mode": "quick"},
        })
    assert response["answer_status"] == "answered"
    assert response["ad_analysis"]["campaigns"]
    for campaign in response["ad_analysis"]["campaigns"]:
        stock = campaign["inventory"]
        assert stock["is_stale"] is False and stock["stale_reason"] is None
        assert stock["updated_at"].startswith(updated.isoformat())
        assert stock["current_stock_risk"] == "critical"
        assert stock["allow_scale_up"] is False


def test_inventory_clock_boundaries(monkeypatch):
    day = date(2026, 12, 11)
    stale = profit_stock._is_inventory_stale
    assert stale(None, day)[0]
    assert not stale(datetime(2026, 12, 9), day)[0]
    assert stale(datetime(2026, 12, 8), day)[0]

    now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
    with patch.object(profit_stock, "datetime", wraps=datetime) as clock:
        clock.now.return_value = now
        monkeypatch.setattr(profit_stock.procurement, "uses_fixed_inventory_date", lambda: False)
        assert not stale(now - timedelta(hours=72), day)[0]
        assert stale(now - timedelta(hours=72, seconds=1), day)[0]

        monkeypatch.setattr(settings, "demo_mode", False)
        assert not stale(now - timedelta(hours=48), day)[0]
        assert stale(now - timedelta(hours=48, seconds=1), day)[0]


def test_stale_inventory_and_historical_stockout_distinction():
    """Stale inventory blocks scale-up; historical zero-sale streak is separated from current healthy stock."""
    with SessionLocal() as db:
        # Mark A300 inventory snapshot stale (10 days before demo date)
        bal_a300 = db.get(InventoryBalance, "inv-a300-fba")
        bal_a300.on_hand = 200
        bal_a300.reserved = 0
        bal_a300.updated_at = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

        # Create a 3-day historical zero-sale gap for A200 (Dec 1-3) while current stock is healthy (220 avail)
        old_orders = db.scalars(
            select(SalesOrder)
            .join(SalesOrderItem)
            .where(
                SalesOrder.store_id == US,
                SalesOrderItem.sku_id == "sku-a200",
                SalesOrder.order_date.between(date(2026, 12, 1), date(2026, 12, 3)),
            )
        ).all()
        for o in old_orders:
            o.status = "cancelled"
        db.commit()

    res = post_ai("ad_diagnosis", ADMIN, {"store_id": US, "extra": {"analysis_mode": "quick"}})
    camps = {c["campaign_id"]: c for c in res["ad_analysis"]["campaigns"]}
    a300 = camps["cmp-a300"]
    assert a300["inventory"]["is_stale"] is True
    assert "过期" in res["summary"]
    assert a300["inventory"]["allow_scale_up"] is False
    assert next(a for a in a300["alternatives"] if a["action_type"] == "scale_up")["feasibility"] == "blocked"

    # Also query A200 directly to check historical stockout distinction
    res_a200 = post_ai(
        "ad_diagnosis",
        ADMIN,
        {"store_id": US, "sku_code": "SKU-A200", "extra": {"analysis_mode": "quick"}},
    )
    a200_inv = res_a200["ad_analysis"]["campaigns"][0]["inventory"]
    assert a200_inv["historical_stockout_detected"] is True
    assert a200_inv["current_stock_risk"] == "healthy"


def test_budget_idempotency_conflict_stale_edit_and_pre_approval_immutable():
    """request_key prevents duplicates, detects conflicts, blocks stale approvals, keeps budget unchanged pre-approval."""
    path = "ads/campaigns/cmp-a100/budget-draft"
    d1 = post_ads(path, ADS, {"new_budget": 48, "reason": "控流测试", "request_key": "rk-bgt-001"})
    assert d1["idempotent_replay"] is False

    # Pre-approval budget MUST remain unchanged (65.00)
    with SessionLocal() as db:
        assert float(db.get(AdCampaign, "cmp-a100").daily_budget) == 65.0

    # Same request_key + same payload => idempotent replay (no duplicate draft)
    d1_dup = post_ads(path, ADS, {"new_budget": 48, "reason": "控流测试", "request_key": "rk-bgt-001"})
    assert d1_dup["idempotent_replay"] is True and d1_dup["draft_id"] == d1["draft_id"]

    # Same request_key + different new_budget => 409 conflict
    post_ads(path, ADS, {"new_budget": 40, "reason": "修改值", "request_key": "rk-bgt-001"}, expected=409)

    # Second concurrent draft created while budget is still 65
    d2 = post_ads(path, ADS, {"new_budget": 44, "reason": "另一草稿", "request_key": "rk-bgt-002"})
    with SessionLocal() as db:
        assert db.scalar(select(func.count(AIActionDraft.id))) == 2

    # Approve first draft -> budget becomes 48
    ap1 = client.post(
        f"/api/ai/drafts/{d1['draft_id']}/approve",
        headers={"X-Demo-User": BOSS},
        json={"approved": True, "note": "同意控流"},
    )
    assert ap1.status_code == 200
    with SessionLocal() as db:
        assert float(db.get(AdCampaign, "cmp-a100").daily_budget) == 48.0

    # Approving second stale draft MUST fail 409 because budget was modified by another approval
    ap2 = client.post(
        f"/api/ai/drafts/{d2['draft_id']}/approve",
        headers={"X-Demo-User": BOSS},
        json={"approved": True},
    )
    assert ap2.status_code == 409
    with SessionLocal() as db:
        assert float(db.get(AdCampaign, "cmp-a100").daily_budget) == 48.0


def test_post_approval_review_observing_and_comparable():
    """Freshly approved draft shows 'observing' (<3 days); historical executed draft shows comparable pre/post metrics."""
    # 1. Approve a draft now -> effective_date is today (no post facts yet -> observing)
    d = post_ads("ads/campaigns/cmp-a100/budget-draft", ADS, {"new_budget": 48, "request_key": "rk-rev-now"})
    ap = client.post(
        f"/api/ai/drafts/{d['draft_id']}/approve",
        headers={"X-Demo-User": BOSS},
        json={"approved": True},
    )
    assert ap.status_code == 200

    # 2. Seed a historical executed draft effective 2026-12-07 (4 post days Dec 7..10 vs 7 prior days Nov 30..Dec 6)
    with SessionLocal() as db:
        hist_draft = AIActionDraft(
            id="ad-hist-review",
            action_type="ad_budget_update",
            title="预算调整 · SP-US-DeskShelf-Exact",
            status="executed",
            request_key="rk-hist-review",
            created_by=ADS,
            approved_by=BOSS,
            executed_ref_id="cmp-a100",
            expires_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
            created_at=datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc),
            payload_json=json.dumps(
                {
                    "store_id": US,
                    "campaign_id": "cmp-a100",
                    "currency": "USD",
                    "old_budget": 70.0,
                    "new_budget": 65.0,
                    "effective_date": "2026-12-07",
                }
            ),
            evidence_json="{}",
        )
        db.add(hist_draft)
        db.add(
            AuditLog(
                id="aud-hist-review",
                user_id=BOSS,
                action="ai.draft_approve_and_execute",
                resource_type="ai_action_draft",
                resource_id="ad-hist-review",
                detail="historical approval",
                trace_id="tr-hist-review",
                created_at=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
            )
        )
        db.commit()

    rev = get_ads(f"ads/reviews?store_id={US}&days=7", ADS)
    by_id = {x["draft_id"]: x for x in rev["items"]}
    assert by_id[d["draft_id"]]["status"] == "observing"
    assert by_id[d["draft_id"]]["after_metrics"]["days_with_data"] < 3
    assert "不等同于本次调整的直接收益" in by_id[d["draft_id"]]["causality_caveat"]

    hist = by_id["ad-hist-review"]
    assert hist["status"] == "comparable"
    assert hist["after_metrics"]["days_with_data"] == 4
    assert hist["before_metrics"]["days_with_data"] == 7
    assert hist["delta_notes"]
    assert "不等同于本次调整的直接收益" in hist["causality_caveat"]


def test_langgraph_autonomous_tool_selection_and_fallbacks():
    """Verify real LangGraph multi-round tool selection, invalid tool/citation rejection, and timeout fallback."""
    calls = {"n": 0}

    def fake_planner(payload, _timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            assert "inspect_ad_keywords" in [x["tool"] for x in payload["available"]]
            return (
                PlannerDecision(
                    decision="investigate",
                    checks=["inspect_ad_keywords", "inspect_ad_inventory_eta"],
                    focus_campaign_id="cmp-a100",
                ),
                "qwen:mock-model",
            )
        # Round 2: cite real gathered evidence IDs
        eids = list(payload["gathered_evidence"].keys())[:3]
        return (
            PlannerDecision(
                decision="finish",
                evidence_ids=eids,
                selected_action_codes=payload["available_action_codes"][:2],
                focus_note="优先复核 SKU-A100 的零转化搜索词，加投前先更新库存。",
            ),
            "qwen:mock-model",
        )

    with patch.object(graph_mod, "invoke_planner_model", side_effect=fake_planner), patch.object(
        type(settings), "qwen_enabled", property(lambda _self: True)
    ):
        res = post_ai("ad_diagnosis", ADMIN, {"store_id": US, "question": "美国站哪些活动浪费预算？"})
    meta = res["ad_analysis"]["run_meta"]
    assert meta["run_mode"] == "model"
    assert meta["model_used"] == "qwen:mock-model"
    assert res["summary"] == "【演示数据】优先复核 SKU-A100 的零转化搜索词，加投前先更新库存。"
    assert meta["rounds"] == 1
    assert meta["model_calls"] == 2
    assert meta["tools_called"] == ["inspect_ad_keywords", "inspect_ad_inventory_eta"]

    # Invalid citation (fabricated evidence ID) MUST be rejected and trigger safe partial degradation
    def fake_bad_citation(_payload, _timeout):
        return (
            PlannerDecision(decision="finish", evidence_ids=["e999_fake"]),
            "qwen:mock-model",
        )

    with patch.object(graph_mod, "invoke_planner_model", side_effect=fake_bad_citation), patch.object(
        type(settings), "qwen_enabled", property(lambda _self: True)
    ):
        bad_res = post_ai("ad_diagnosis", ADMIN, {"store_id": US})
    assert bad_res["ad_analysis"]["run_meta"]["run_mode"] == "partial"
    assert bad_res["ad_analysis"]["run_meta"]["fallback_reason"]
    assert bad_res["ad_analysis"]["campaigns"]  # Deterministic data still intact

    # Timeout MUST degrade cleanly and record unfinished_items
    def fake_timeout(_payload, _timeout):
        raise TimeoutError("simulated timeout")

    with patch.object(graph_mod, "invoke_planner_model", side_effect=fake_timeout), patch.object(
        type(settings), "qwen_enabled", property(lambda _self: True)
    ):
        to_res = post_ai("ad_diagnosis", ADMIN, {"store_id": US})
    assert to_res["ad_analysis"]["run_meta"]["run_mode"] == "partial"
    assert "超时" in (to_res["ad_analysis"]["run_meta"]["fallback_reason"] or "")
    assert to_res["ad_analysis"]["run_meta"]["unfinished_items"]


def test_agent04_sales_anomaly_still_works():
    """Ensure Agent 04 in shared sales_ads/tools.py remains completely unaffected."""
    res = post_ai("sales_anomaly", OPS, {"store_id": US})
    assert res["success"] is True
    assert res["agent_id"] == "Agent 04"
    assert res["scenario"] == "sales_anomaly"


@pytest.mark.skipif(
    os.environ.get("AGENT05_LIVE") != "1" or not settings.qwen_enabled,
    reason="需设置 AGENT05_LIVE=1 且配置 DASHSCOPE_API_KEY 后运行真实 Qwen 专项验证",
)
def test_live_qwen_agent05_demo_question_and_permission_isolation():
    """Live real-Qwen verification on sanitized demo samples for admin and ads_specialist."""
    # 1. Admin asks the core demo question
    admin_res = post_ai(
        "ad_diagnosis",
        ADMIN,
        {
            "store_id": US,
            "sales_window_days": 7,
            "question": "美国站哪些活动浪费预算？如果 A100 快断货还该加投吗？",
            "extra": {"ad_type": "SP", "analysis_mode": "auto"},
        },
    )
    meta = admin_res["ad_analysis"]["run_meta"]
    assert admin_res["model_used"].startswith("qwen:"), admin_res
    assert meta["run_mode"] == "model", meta
    assert meta["rounds"] >= 1 and meta["model_calls"] >= 2
    assert admin_res["ad_analysis"]["currency_groups"][0]["spend"] == 520.0
    assert admin_res["ad_analysis"]["currency_groups"][0]["attributed_sales"] == 1132.0
    assert admin_res["ad_analysis"]["currency_groups"][0]["acos_pct"] == 45.94
    assert admin_res["draft_ref"] is None

    # 2. Ads specialist asks the same question — real Qwen must run without profit tool or profit leakage
    ads_res = post_ai(
        "ad_diagnosis",
        ADS,
        {
            "store_id": US,
            "sales_window_days": 7,
            "question": "美国站哪些活动浪费预算？如果 A100 快断货还该加投吗？",
            "extra": {"ad_type": "SP", "analysis_mode": "auto"},
        },
    )
    ads_meta = ads_res["ad_analysis"]["run_meta"]
    assert ads_res["model_used"].startswith("qwen:"), ads_res
    assert ads_meta["run_mode"] == "model", ads_meta
    assert ads_res["ad_analysis"]["profit_visibility"] == "restricted"
    assert "inspect_ad_profit_breakeven" not in ads_meta["tools_called"]
    assert "40.81" not in json.dumps(ads_res, ensure_ascii=False)
