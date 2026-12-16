"""Comprehensive Agent 07 tests: joint ETA timeline, real business edge cases, RBAC, LangGraph fallback, MySQL+SQLite parity, and read-only guarantees."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.ai.agents.inventory.eta_investigation.contracts import LogisticsPlannerDecision
from app.ai.agents.inventory.eta_investigation.timeline import simulate_joint_timeline
from app.ai.graphs import shipment_eta_graph
from app.core.config import settings
from app.core.database import Base, SessionLocal
from app.core.security import UserContext
from app.main import app
from app.models.entities import (
    AIActionDraft,
    FbaShipmentPlan,
    FbaShipmentPlanItem,
    FreightBill,
    HandoffTodo,
    InventoryBalance,
    PurchaseOrder,
    SalesOrder,
    SalesOrderItem,
    Shipment,
    TrackingNode,
)
from app.seed import FBA_UK, FBA_US, SZ, UK, US, seed_demo_data

client = TestClient(app)
pytestmark = pytest.mark.usefixtures("fresh_demo_db")


def call_agent07(payload: dict | None = None, user: str = "admin", status: int = 200) -> dict:
    res = client.post(
        "/api/ai/scenarios/logistics_eta_risk",
        headers={"X-Demo-User": user},
        json=payload or {},
    )
    assert res.status_code == status, res.text
    return res.json()


def _business_snapshot() -> dict[str, str]:
    """Capture row-level content hashes of key business tables to prove strict read-only behavior."""
    tables = [
        ("shipments", Shipment),
        ("tracking_nodes", TrackingNode),
        ("inventory_balances", InventoryBalance),
        ("fba_shipment_plans", FbaShipmentPlan),
        ("fba_shipment_plan_items", FbaShipmentPlanItem),
        ("freight_bills", FreightBill),
        ("ai_action_drafts", AIActionDraft),
        ("purchase_orders", PurchaseOrder),
        ("handoff_todos", HandoffTodo),
    ]
    out: dict[str, str] = {}
    with SessionLocal() as db:
        for name, model in tables:
            rows = []
            for obj in db.scalars(select(model)).all():
                cols = {c.name: getattr(obj, c.name) for c in model.__table__.columns}
                rows.append(cols)
            rows.sort(key=lambda r: str(r.get("id")))
            out[name] = sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
    return out


# ==============================================================================
# 1. Fixed benchmark arithmetic (exact Agent 07 spec)
# ==============================================================================
def test_fixed_benchmark_single_and_two_shipment_timeline():
    as_of = date(2026, 12, 11)
    # Day 1 initial available=20, daily demand=10, no backorders, start-of-day arrival immediately sellable
    # Planned Day 3 arrival 30 -> delayed to Day 5 arrival 30
    shp1 = {
        "shipment_no": "BENCH-1",
        "shipment_type": "fba_inbound",
        "status": "delayed",
        "remaining_qty": 30,
        "planned_eta": as_of + timedelta(days=3),
        "estimated_eta": as_of + timedelta(days=5),
    }
    sim1 = simulate_joint_timeline(
        as_of=as_of,
        initial_available=20,
        daily_demand=10,
        shipments=[shp1],
        horizon_days=7,
        arrival_buffer_days=0,
    )
    assert sim1["calculable"] is True
    assert sim1["first_stockout_day"] == 3
    assert sim1["recovery_day"] == 5
    assert sim1["delay_added_shortage_qty"] == 20
    assert sim1["delay_added_stockout_days"] == 2
    assert [(w["start_day"], w["end_day"], w["lost_qty"]) for w in sim1["delay_added_windows"]] == [(3, 4, 20)]

    # Add second shipment arriving Day 3 with 10 sellable -> only Day 4 lacks 10 units
    shp2 = {
        "shipment_no": "BENCH-2",
        "shipment_type": "fba_inbound",
        "status": "shipped",
        "remaining_qty": 10,
        "planned_eta": as_of + timedelta(days=3),
        "estimated_eta": as_of + timedelta(days=3),
    }
    sim2 = simulate_joint_timeline(
        as_of=as_of,
        initial_available=20,
        daily_demand=10,
        shipments=[shp1, shp2],
        horizon_days=7,
        arrival_buffer_days=0,
    )
    assert sim2["first_stockout_day"] == 4
    assert sim2["recovery_day"] == 5
    assert sim2["total_shortage_qty"] == 10
    assert sim2["total_stockout_days"] == 1
    assert sim2["delay_added_shortage_qty"] == 10
    assert sim2["delay_added_stockout_days"] == 1
    assert [(w["start_day"], w["end_day"], w["lost_qty"]) for w in sim2["stockout_windows"]] == [(4, 4, 10)]


# ==============================================================================
# 2. Partial receipt, duplicate tracking, missing ETA, cancelled & non-supply exclusion
# ==============================================================================
def test_partial_receipt_duplicate_tracking_missing_eta_and_cancelled_not_double_counted():
    as_of = date(2026, 12, 11)
    with SessionLocal() as db:
        # Remove seed UK shipment so we control exact shipments at wh-fba-uk
        db.delete(db.get(TrackingNode, "ND-400"))
        db.flush()
        db.delete(db.get(Shipment, "shp-fba-400"))
        db.flush()
        bal = db.get(InventoryBalance, "inv-a400-fba")
        bal.on_hand, bal.reserved, bal.inbound = 20, 0, 50  # available=20, inbound=50 (40 partial + 10 second)

        # Partially received FBA plan: shipped 60, received 20 -> remaining MUST be 40 (not 60!)
        plan = FbaShipmentPlan(
            id="plan-part-07",
            plan_no="TRF-PART-07",
            from_warehouse_id=SZ,
            to_warehouse_id=FBA_UK,
            store_id=UK,
            carrier="DHL-Air-Demo",
            channel_code="AIR-UK",
            planned_eta=as_of + timedelta(days=3),
            status="partially_received",
            shipment_no="FBA-PART-07",
            created_by="u-admin",
            items=[
                FbaShipmentPlanItem(
                    id="pitem-part-07",
                    sku_id="sku-a400",
                    planned_qty=60,
                    shipped_qty=60,
                    received_qty=20,
                )
            ],
        )
        db.add(plan)
        db.flush()

        s_partial = Shipment(
            id="shp-part-07",
            shipment_no="FBA-PART-07",
            shipment_type="fba_inbound",
            warehouse_id=FBA_UK,
            sku_id="sku-a400",
            qty=60,
            carrier="DHL-Air-Demo",
            tracking_no="FBA-PART-07",
            planned_eta=as_of + timedelta(days=3),
            estimated_eta=as_of + timedelta(days=6),
            status="delayed",
            request_key="fba-shipment:pitem-part-07",
        )
        # Missing ETA shipment
        s_missing_eta = Shipment(
            id="shp-noeta-07",
            shipment_no="FBA-NOETA-07",
            shipment_type="fba_inbound",
            warehouse_id=FBA_UK,
            sku_id="sku-a400",
            qty=10,
            carrier="UPS-Demo",
            tracking_no="UPS-NOETA-07",
            planned_eta=as_of + timedelta(days=4),
            estimated_eta=None,
            status="shipped",
            request_key="req-noeta-07",
        )
        # Cancelled shipment (must be excluded!)
        s_cancelled = Shipment(
            id="shp-cancel-07",
            shipment_no="FBA-CANCEL-07",
            shipment_type="fba_inbound",
            warehouse_id=FBA_UK,
            sku_id="sku-a400",
            qty=100,
            carrier="DHL-Air-Demo",
            tracking_no="CANCEL-07",
            planned_eta=as_of + timedelta(days=2),
            estimated_eta=as_of + timedelta(days=2),
            status="cancelled",
            request_key="req-cancel-07",
        )
        # Sales fulfillment outbound (must NEVER be counted as replenishment supply!)
        s_outbound = Shipment(
            id="shp-sales-07",
            shipment_no="OUT-SALES-07",
            shipment_type="sales_fulfillment",
            warehouse_id=FBA_UK,
            sku_id="sku-a400",
            qty=50,
            carrier="RoyalMail-Demo",
            tracking_no="RM-07",
            planned_eta=as_of + timedelta(days=1),
            estimated_eta=as_of + timedelta(days=1),
            status="shipped",
            request_key="req-sales-07",
        )
        db.add_all([s_partial, s_missing_eta, s_cancelled, s_outbound])
        db.flush()
        # Duplicate tracking nodes on s_partial
        db.add_all([
            TrackingNode(
                id="nd-dup-1", shipment_id="shp-part-07", sequence=1, stage="目的港清关",
                detail="清关中", eta=as_of + timedelta(days=6), exception="目的港清关查验",
                owner="物流专员", author="管理员", author_id="u-admin",
                request_key="dup-1", fingerprint="fp1",
                created_at=datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc),
            ),
            TrackingNode(
                id="nd-dup-2", shipment_id="shp-part-07", sequence=2, stage="目的港清关",
                detail="清关中", eta=as_of + timedelta(days=6), exception="目的港清关查验",
                owner="物流专员", author="管理员", author_id="u-admin",
                request_key="dup-2", fingerprint="fp2",
                created_at=datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc),
            ),
        ])
        db.commit()

    body = call_agent07({"warehouse_id": FBA_UK, "extra": {"analysis_mode": "rules"}})
    la = body["logistics_analysis"]
    # Remaining total = 40 (partial) + 10 (no-eta) = 50; NEVER 60+10+100+50 or balance.inbound + shipments!
    assert la["overview"]["active_shipment_count"] == 2
    assert la["overview"]["active_remaining_qty"] == 50
    assert la["overview"]["excluded_non_supply_count"] == 2
    partial_row = next(s for s in la["priority_queue"] if s["shipment_no"] == "FBA-PART-07")
    assert partial_row["remaining_qty"] == 40 and partial_row["received_qty"] == 20
    assert "duplicate_tracking_nodes" in partial_row["anomaly_codes"]
    noeta_row = next(s for s in la["priority_queue"] if s["shipment_no"] == "FBA-NOETA-07")
    assert "eta_missing" in noeta_row["anomaly_codes"]
    tl = la["timelines"][0]
    assert tl["shipments_remaining_total"] == 50
    assert tl["inbound_reconciliation"]["status"] == "matched"
    # Excluded shipments inside simulation must include FBA-NOETA-07 (missing ETA)
    assert any(x["shipment_no"] == "FBA-NOETA-07" for x in tl["simulation"]["excluded_shipments"])


# ==============================================================================
# 3. Business edge cases: delayed-but-safe, planned-gap-only, staggered multi-shipment,
#    cross-country SKU, missing sales days, no sales, out-of-order node, arrived-not-shelved, no quote
# ==============================================================================
def test_delayed_but_stock_sufficient_and_planned_gap_only():
    as_of = date(2026, 12, 11)
    # Case A: Delayed by 5 days, but initial available = 200 (daily 4 => 50 days cover) -> NO stockout!
    with SessionLocal() as db:
        bal = db.get(InventoryBalance, "inv-a400-fba")
        bal.on_hand, bal.reserved = 200, 0
        db.commit()
    res_safe = call_agent07({"warehouse_id": FBA_UK, "extra": {"analysis_mode": "rules", "horizon_days": 20}})
    tl_safe = res_safe["logistics_analysis"]["timelines"][0]
    assert tl_safe["risk_classification"] == "delayed_stock_sufficient"
    assert tl_safe["simulation"]["total_shortage_qty"] == 0
    assert tl_safe["simulation"]["delay_added_shortage_qty"] == 0
    # Already shipped -> switch_channel MUST be infeasible
    comp = res_safe["logistics_analysis"]["remediation_comparisons"][0]
    switch_opt = next(o for o in comp["options"] if o["option_code"] == "switch_channel")
    assert switch_opt["feasible"] is False

    # Case B: Not delayed (planned == estimated == +10d), but available=4 (1 day cover) -> planned baseline shortage ONLY!
    with SessionLocal() as db:
        bal = db.get(InventoryBalance, "inv-a400-fba")
        bal.on_hand, bal.reserved = 4, 0
        shp = db.get(Shipment, "shp-fba-400")
        shp.planned_eta = as_of + timedelta(days=10)
        shp.estimated_eta = as_of + timedelta(days=10)
        shp.status = "shipped"
        db.commit()
    res_planned = call_agent07({"warehouse_id": FBA_UK, "extra": {"analysis_mode": "rules", "horizon_days": 15}})
    tl_planned = res_planned["logistics_analysis"]["timelines"][0]
    assert tl_planned["risk_classification"] == "planned_baseline_stockout"
    assert tl_planned["simulation"]["delay_added_shortage_qty"] == 0
    assert tl_planned["simulation"]["planned_shortage_qty"] > 0
    assert tl_planned["simulation"]["total_shortage_qty"] == tl_planned["simulation"]["planned_shortage_qty"]


def test_multi_shipment_focus_drilldown_and_cross_country_site_demand():
    as_of = date(2026, 12, 11)
    with SessionLocal() as db:
        # SKU-A300 sells in US (6/day in seed). Add UK sales of 20/day for SKU-A300 + 2 staggered US shipments!
        for d_off in range(1, 8):
            d = as_of - timedelta(days=d_off)
            db.add(SalesOrder(
                id=f"so-uk-a300-{d_off}", order_no=f"SO-UK-A300-{d_off}",
                platform_order_no=f"UK-A300-{d_off}", store_id=UK, order_date=d,
                currency="GBP", status="shipped",
                items=[SalesOrderItem(id=f"soi-uk-a300-{d_off}", sku_id="sku-a300", ordered_qty=20, shipped_qty=20, unit_price=Decimal("16.99"))],
            ))
        bal = db.get(InventoryBalance, "inv-a300-fba")
        bal.on_hand, bal.reserved, bal.inbound = 18, 0, 80  # available=18 (US 6/day => 3 days!)
        db.add_all([
            Shipment(
                id="shp-a300-1", shipment_no="FBA-A300-01", shipment_type="fba_inbound",
                warehouse_id=FBA_US, sku_id="sku-a300", qty=30, carrier="Matson-Sea-Demo",
                tracking_no="MAT-300-1", planned_eta=as_of + timedelta(days=3),
                estimated_eta=as_of + timedelta(days=6), status="delayed", request_key="req-a300-1",
            ),
            Shipment(
                id="shp-a300-2", shipment_no="FBA-A300-02", shipment_type="fba_inbound",
                warehouse_id=FBA_US, sku_id="sku-a300", qty=50, carrier="DHL-Air-Demo",
                tracking_no="DHL-300-2", planned_eta=as_of + timedelta(days=4),
                estimated_eta=as_of + timedelta(days=4), status="shipped", request_key="req-a300-2",
            ),
        ])
        db.commit()

    # Single-shipment drill-down on FBA-A300-01 MUST retain FBA-A300-02 as background!
    res = call_agent07({"extra": {"shipment_id": "shp-a300-1", "analysis_mode": "rules", "horizon_days": 10}})
    la = res["logistics_analysis"]
    assert len(la["priority_queue"]) == 2
    focus = next(s for s in la["priority_queue"] if s["shipment_no"] == "FBA-A300-01")
    bg = next(s for s in la["priority_queue"] if s["shipment_no"] == "FBA-A300-02")
    assert focus["is_focus"] is True and bg["is_background"] is True

    tl = la["timelines"][0]
    # US site demand MUST be 6.0/day (NOT 26.0/day mixed with UK!)
    assert tl["demand"]["daily_demand"] == 6.0
    assert tl["cross_site_diff_note"] is not None
    # With 18 available, 6/day demand, and Day 4 arrival of 50 (background shipment):
    # Day 1: 18-6=12, Day 2: 12-6=6, Day 3: 6-6=0, Day 4: 0+50-6=44 -> ZERO stockout!
    assert tl["simulation"]["total_shortage_qty"] == 0


def test_out_of_order_node_arrived_not_shelved_missing_sales_days_and_manual_freight_trial():
    as_of = date(2026, 12, 11)
    with SessionLocal() as db:
        # Delete 2 days of UK orders to create missing sales days
        for so in db.scalars(select(SalesOrder).where(SalesOrder.store_id == UK, SalesOrder.order_date.in_([as_of - timedelta(days=2), as_of - timedelta(days=4)]))):
            db.delete(so)
        # Add out-of-order tracking node + arrived-not-shelved stage on shp-fba-400
        db.add_all([
            TrackingNode(
                id="nd-ooo-2", shipment_id="shp-fba-400", sequence=2, stage="预约派送",
                detail="迟到旧时间节点测试", eta=as_of + timedelta(days=8), exception="无异常",
                owner="物流专员", author="管理员", author_id="u-admin",
                request_key="ooo-2", fingerprint="ooo2",
                created_at=datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc),  # older than seq=1 (Dec 10)!
            ),
            TrackingNode(
                id="nd-arr-3", shipment_id="shp-fba-400", sequence=3, stage="已到达目的仓",
                detail="承运已送达目的仓，等待仓库签收上架", eta=as_of, exception="无异常",
                owner="物流专员", author="管理员", author_id="u-admin",
                request_key="arr-3", fingerprint="arr3",
                created_at=datetime(2026, 12, 11, 7, 0, tzinfo=timezone.utc),
            ),
        ])
        shp = db.get(Shipment, "shp-fba-400")
        shp.estimated_eta = as_of  # arrived today, NOT yet received into inventory!
        # Remove freight bills so quote_missing is triggered
        for b in db.scalars(select(FreightBill)):
            db.delete(b)
        db.commit()

    res = call_agent07({"warehouse_id": FBA_UK, "extra": {"analysis_mode": "rules"}})
    la = res["logistics_analysis"]
    shp = la["priority_queue"][0]
    assert shp["node_out_of_order"] is True
    assert shp["arrived_not_shelved"] is True
    assert "arrived_not_shelved" in shp["anomaly_codes"]
    tl = la["timelines"][0]
    assert len(tl["demand"]["missing_days"]) >= 2
    # Arrived-not-shelved with eta == as_of MUST NOT be counted as sellable!
    assert any("未签收上架" in x["reason"] for x in tl["simulation"]["excluded_shipments"])
    # Missing freight quote -> incremental_cost is None, NOT fabricated!
    comp = la["remediation_comparisons"][0]
    exp_opt = next(o for o in comp["options"] if o["option_code"] == "partial_expedite")
    assert exp_opt["incremental_cost"] is None
    assert exp_opt["cost_status"] == "quote_missing"

    # Explicit manual freight trial with domestic stock -> computes clearly tagged manual assumption
    with SessionLocal() as db:
        db.add(InventoryBalance(
            id="inv-a400-cn", sku_id="sku-a400", warehouse_id=SZ,
            on_hand=30, reserved=0, inspection_hold=0, inbound=0, damaged=0, avg_age_days=10,
        ))
        db.commit()
    res_trial = call_agent07({
        "warehouse_id": FBA_UK,
        "extra": {
            "analysis_mode": "rules",
            "manual_expedite_rate": "5.50",
            "manual_expedite_currency": "GBP",
            "manual_expedite_days": 3,
            "manual_expedite_qty": 20,
        },
    })
    exp_trial = next(
        o for o in res_trial["logistics_analysis"]["remediation_comparisons"][0]["options"]
        if o["option_code"] == "partial_expedite"
    )
    assert exp_trial["is_manual_assumption"] is True
    assert exp_trial["currency"] == "GBP"
    assert exp_trial["incremental_cost"] == 110.0


def test_post_arrival_variance_review_insufficient_vs_sufficient():
    as_of = date(2026, 12, 11)
    # Initial seed has 0 delivered fba_inbound shipments -> insufficient
    res0 = call_agent07({"extra": {"analysis_mode": "rules"}})
    rev0 = res0["logistics_analysis"]["delivery_review"]
    assert rev0["completed_sample_count"] == 0
    assert rev0["sample_sufficiency"] == "insufficient"

    # Seed 3 delivered fba_inbound shipments with planned_eta -> sufficient
    with SessionLocal() as db:
        for i, diff in enumerate((-1, 0, 4), start=1):
            db.add(Shipment(
                id=f"shp-del-{i}", shipment_no=f"FBA-DEL-0{i}", shipment_type="fba_inbound",
                warehouse_id=FBA_US, sku_id="sku-a100", qty=20, carrier="Matson-Sea-Demo",
                tracking_no=f"DEL-{i}", planned_eta=as_of - timedelta(days=5),
                estimated_eta=as_of - timedelta(days=5 - diff), status="delivered",
                request_key=f"req-del-{i}",
            ))
        db.commit()
    res3 = call_agent07({"warehouse_id": FBA_US, "extra": {"analysis_mode": "rules"}})
    rev3 = res3["logistics_analysis"]["delivery_review"]
    assert rev3["completed_sample_count"] == 3
    assert rev3["sample_sufficiency"] == "sufficient"
    assert rev3["on_time_rate_pct"] == 66.7
    assert rev3["avg_variance_days"] == 1.0


# ==============================================================================
# 4. RBAC, cross-warehouse unauthorized, warehouse money hiding, extra injection
# ==============================================================================
def test_rbac_cross_warehouse_money_hiding_and_extra_override_blocked():
    # Warehouse user (wh_wang: only wh-sz-cn, can_view_money=False)
    res_wh = call_agent07({"extra": {"analysis_mode": "rules"}}, user="wh_wang")
    la_wh = res_wh["logistics_analysis"]
    assert la_wh["cost_visible"] is False
    assert "FBA-INB-" not in json.dumps(res_wh, ensure_ascii=False)
    assert "SKU-A400" not in json.dumps(res_wh, ensure_ascii=False)
    assert any(r["tool"] == "inspect_freight_quotes_and_costs" for r in la_wh["restricted_tools"])

    # Warehouse user trying cross-warehouse or shipment drill-down or manual freight trial -> 403
    call_agent07({"warehouse_id": FBA_UK}, user="wh_wang", status=403)
    call_agent07({"extra": {"shipment_id": "shp-fba-400"}}, user="wh_wang", status=403)
    call_agent07(
        {"extra": {"manual_expedite_rate": "5.00", "manual_expedite_currency": "USD"}},
        user="wh_wang",
        status=403,
    )

    # User without logistics module (us_ops) -> 403
    call_agent07({}, user="us_ops", status=403)

    # Extra trying to override scope or permissions -> 422
    call_agent07({"extra": {"warehouse_id": FBA_UK}}, user="admin", status=422)
    call_agent07({"extra": {"store_id": UK}}, user="admin", status=422)
    call_agent07({"extra": {"role": "admin"}}, user="admin", status=422)
    call_agent07({"extra": {"unknown_param": 1}}, user="admin", status=422)


# ==============================================================================
# 5. Model degradation, illegal tool / fabricated citation interception, concurrent edit
# ==============================================================================
def test_model_degradation_invalid_tool_fake_citation_and_concurrent_change(monkeypatch):
    # (a) Missing API key -> explicit rules fallback, NOT qwen
    monkeypatch.setattr(settings, "dashscope_api_key", "")
    res_nokey = call_agent07({"warehouse_id": FBA_UK})
    assert res_nokey["model_used"].startswith("deterministic-fallback")
    assert res_nokey["logistics_analysis"]["run_meta"]["run_mode"] == "rules"
    assert res_nokey["logistics_analysis"]["run_meta"]["fallback_reason"]

    # Enable fake key to test planner error handling
    monkeypatch.setattr(settings, "dashscope_api_key", "sk-test-dummy")

    # (b) Timeout -> graceful fallback
    def _timeout(payload, timeout):
        raise TimeoutError("simulated timeout")

    monkeypatch.setattr(shipment_eta_graph, "invoke_logistics_planner", _timeout)
    res_to = call_agent07({"warehouse_id": FBA_UK})
    assert res_to["model_used"].startswith("deterministic-fallback")
    assert "超时" in (res_to["logistics_analysis"]["run_meta"]["fallback_reason"] or "")

    # (c) Illegal / unauthorized tool -> intercepted
    def _illegal_tool(payload, timeout):
        return (
            LogisticsPlannerDecision(decision="investigate", checks=["delete_all_shipments"]),
            "qwen:qwen-plus",
        )

    monkeypatch.setattr(shipment_eta_graph, "invoke_logistics_planner", _illegal_tool)
    res_bad_tool = call_agent07({"warehouse_id": FBA_UK})
    assert res_bad_tool["model_used"].startswith("deterministic-fallback")
    assert "非法" in (res_bad_tool["logistics_analysis"]["run_meta"]["fallback_reason"] or "")

    # (d) Fabricated citation -> intercepted
    def _fake_cite(payload, timeout):
        return (
            LogisticsPlannerDecision(
                decision="finish",
                evidence_ids=["FAKE-999"],
                recommendation_reason="编造结论",
            ),
            "qwen:qwen-plus",
        )

    monkeypatch.setattr(shipment_eta_graph, "invoke_logistics_planner", _fake_cite)
    res_fake = call_agent07({"warehouse_id": FBA_UK})
    assert res_fake["model_used"].startswith("deterministic-fallback")
    assert "不存在的证据编号" in (res_fake["logistics_analysis"]["run_meta"]["fallback_reason"] or "")

    # (e) Concurrent change during inference -> snapshot_changed == True
    calls = {"n": 0}

    def _mutate_during_call(payload, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            with SessionLocal() as db:
                shp = db.get(Shipment, "shp-fba-400")
                shp.estimated_eta = date(2026, 12, 28)
                db.commit()
            return (
                LogisticsPlannerDecision(
                    decision="finish",
                    evidence_ids=list(payload["gathered_evidence"].keys())[:1],
                    recommendation_reason="核对完成",
                ),
                "qwen:qwen-plus",
            )
        return (
            LogisticsPlannerDecision(decision="finish", evidence_ids=list(payload["gathered_evidence"].keys())[:1]),
            "qwen:qwen-plus",
        )

    monkeypatch.setattr(shipment_eta_graph, "invoke_logistics_planner", _mutate_during_call)
    res_conc = call_agent07({"warehouse_id": FBA_UK})
    assert res_conc["logistics_analysis"]["run_meta"]["snapshot_changed"] is True
    assert res_conc["answer_status"] == "partial"


# ==============================================================================
# 6. Strict Read-Only Proof & Repeat Request Consistency
# ==============================================================================
def test_strict_read_only_and_idempotent_repeat_calls():
    before = _business_snapshot()
    r1 = call_agent07({"sku_code": "SKU-A400", "extra": {"analysis_mode": "rules"}})
    r2 = call_agent07({"sku_code": "SKU-A400", "extra": {"analysis_mode": "rules"}})
    after = _business_snapshot()

    assert before == after, "Agent 07 analysis MUST NOT modify any business table!"
    assert r1["requires_approval"] is False and r1["draft_ref"] is None
    assert r1["logistics_analysis"]["overview"] == r2["logistics_analysis"]["overview"]
    assert r1["logistics_analysis"]["timelines"] == r2["logistics_analysis"]["timelines"]


# ==============================================================================
# 7. SQLite & MySQL Parity Check (in-memory SQLite vs MySQL fixture)
# ==============================================================================
def test_sqlite_and_mysql_parity():
    # Run on MySQL (fixture)
    mysql_res = call_agent07({"warehouse_id": FBA_UK, "extra": {"analysis_mode": "rules"}})

    # Run identical graph on isolated in-memory SQLite
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    LocalSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with LocalSession() as db:
        seed_demo_data(db)
        admin = UserContext(
            user_id="u-admin",
            username="admin",
            display_name="管理员",
            role="admin",
            allowed_store_ids=["*"],
            allowed_warehouse_ids=["*"],
            allowed_modules=["dashboard", "catalog", "procurement", "sales", "inventory", "logistics", "ads", "finance", "rma", "ai_workbench", "system"],
            allowed_actions=["ops", "listing", "purchase", "stock", "ads", "refund", "final", "coordinate", "download"],
        )
        sqlite_resp = shipment_eta_graph.run_shipment_eta_graph(
            db, admin, {"warehouse_id": FBA_UK, "extra": {"analysis_mode": "rules"}}
        )
    sqlite_res = sqlite_resp.model_dump(mode="json")

    assert sqlite_res["evidence"][0]["value"] == mysql_res["evidence"][0]["value"] == 8.0
    assert sqlite_res["logistics_analysis"]["overview"] == mysql_res["logistics_analysis"]["overview"]
    assert (
        sqlite_res["logistics_analysis"]["timelines"][0]["simulation"]["total_shortage_qty"]
        == mysql_res["logistics_analysis"]["timelines"][0]["simulation"]["total_shortage_qty"]
    )
    assert (
        sqlite_res["logistics_analysis"]["timelines"][0]["simulation"]["delay_added_shortage_qty"]
        == mysql_res["logistics_analysis"]["timelines"][0]["simulation"]["delay_added_shortage_qty"]
    )


# ==============================================================================
# 8. Live Qwen Verification (Sufficient Evidence + Insufficient Evidence)
# ==============================================================================
@pytest.mark.skipif(not settings.qwen_enabled, reason="未配置 DASHSCOPE_API_KEY；跳过 Agent 07 真实 Qwen 验证")
def test_live_qwen_sufficient_and_insufficient_evidence():
    # Case 1: Sufficient evidence (SKU-A400 delayed shipment with tracking node + sales + freight bill)
    res_full = call_agent07({"warehouse_id": FBA_UK, "question": "A400 这票英国货件晚了多久？会不会断货？现有哪种补救最可行？"})
    assert res_full["model_used"].startswith("qwen:"), res_full["model_used"]
    assert res_full["trace_id"].startswith("tr-")
    meta1 = res_full["logistics_analysis"]["run_meta"]
    assert meta1["run_mode"] == "model" and meta1["accepted_calls"] >= 1
    assert res_full["logistics_analysis"]["model_notes"]["selected_evidence_ids"]

    # Case 2: Insufficient evidence (missing ETA + no tracking nodes)
    with SessionLocal() as db:
        db.delete(db.get(TrackingNode, "ND-400"))
        shp = db.get(Shipment, "shp-fba-400")
        shp.estimated_eta = None
        db.commit()
    res_gap = call_agent07({"warehouse_id": FBA_UK, "question": "查一下这票货什么时候到、会不会断货？"})
    assert res_gap["model_used"].startswith("qwen:"), res_gap["model_used"]
    assert res_gap["answer_status"] == "partial"
    assert res_gap["evidence"][0]["value"] is None
    assert res_gap["missing_items"]
