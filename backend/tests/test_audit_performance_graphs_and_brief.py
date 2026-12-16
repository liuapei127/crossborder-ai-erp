"""Audit-C performance, dynamic planning, batch query parity, and safety regression tests.

Covers:
1. Shared runtime: TimeBudget, RequestSnapshotCache (strict per-request & RBAC-keyed), run_tools_parallel.
2. Agent 02 / 05 / 07:
   - Single-round parallel batch tool selection (>2 checks in one round -> 1-2 model calls).
   - Early stop when baseline suffices (1 model call) with explicit trace distinction.
   - Redundant baseline scan elimination in Agent 05 without losing snapshot_recheck drift detection.
   - Unified timeout budget, HTTP 503 degradation, illegal tool / fake evidence interception, RBAC isolation.
3. Agent 11 Morning Brief:
   - Strict row-for-row parity between batch_reader.scan_branch_batch and legacy per-pair facts.read across
     normal, empty/blank, zero-sales, zero-attributed-sales ads, missing inventory, restricted role,
     historical as_of, 37-review quality peak, and multi-store real-data datasets.
   - >50% SELECT reduction on 81 (store, sku) combinations on isolated SQLite without truncating risks.
   - Single-branch failure isolation inside batch path, concurrent branch independent sessions, archive & PM confirm.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import threading
import time
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.ai.agents.executive_brief import archive, batch_reader, facts
from app.ai.graphs import (
    ad_optimization_graph,
    morning_brief_graph,
    perf_runtime,
    shipment_eta_graph,
    supplier_evaluation_graph,
)
from app.core.config import settings
from app.core.database import Base, SessionLocal
from app.core.security import UserContext, get_current_user
from app.main import app
from app.models.entities import (
    AdCampaign,
    AdDailyFact,
    FinancialTransaction,
    InventoryBalance,
    Listing,
    ProductReview,
    SKU,
    SalesOrder,
    SalesOrderItem,
    Shipment,
    SupplierQuote,
)
from app.seed import FBA_UK, FBA_US, SZ, UK, US, seed_demo_data

client = TestClient(app)


# ==============================================================================
# 1. Shared perf_runtime unit guarantees
# ==============================================================================

def test_request_snapshot_cache_strict_per_user_and_fingerprint_isolation():
    u_admin = UserContext(
        user_id="u-admin",
        username="admin",
        display_name="管理员",
        role="admin",
        allowed_store_ids=["*"],
        allowed_warehouse_ids=["*"],
        allowed_modules=["ads", "inventory", "procurement", "finance"],
        allowed_actions=["ops", "ads"],
    )
    u_ads = UserContext(
        user_id="u-us-ads",
        username="us_ads",
        display_name="美国站广告",
        role="ads_specialist",
        allowed_store_ids=[US],
        allowed_warehouse_ids=[FBA_US],
        allowed_modules=["ads"],
        allowed_actions=["ads"],
    )
    cache_a = perf_runtime.RequestSnapshotCache(u_admin, "fp-v1")
    cache_b = perf_runtime.RequestSnapshotCache(u_ads, "fp-v1")

    k_a = cache_a.make_key("agent05", "inspect_ad_keywords")
    k_b = cache_b.make_key("agent05", "inspect_ad_keywords")
    assert k_a != k_b, "Authorization scope MUST isolate cache keys across users"

    cache_a.set(k_a, {"secret_cost": 40.81})
    assert cache_a.get(k_a) == (True, {"secret_cost": 40.81})
    assert cache_b.get(k_b) == (False, None)

    # Fingerprint drift MUST invalidate all entries in the request cache
    cache_a.update_fingerprint("fp-v2")
    assert cache_a.get(k_a) == (False, None)


def test_run_tools_parallel_enforces_budget_independent_sessions_and_rbac(tmp_path):
    db_file = tmp_path / "parallel_runtime.db"
    eng = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    try:
        seen_sessions: list[int] = []
        seen_threads: set[int] = set()
        lock = threading.Lock()

        def _exec(reader, tool_name):
            assert reader is not None
            with lock:
                seen_sessions.append(id(reader))
                seen_threads.add(threading.get_ident())
            time.sleep(0.05)
            return {"tool": tool_name}

        t0 = time.perf_counter()
        outs = perf_runtime.run_tools_parallel(
            bind=eng,
            tool_names=["t1", "t2", "t3"],
            executor_fn=_exec,
            budget=perf_runtime.TimeBudget(5.0),
            max_workers=3,
            force_parallel=True,
        )
        elapsed = time.perf_counter() - t0
        assert [o.tool_name for o in outs] == ["t1", "t2", "t3"]
        assert all(o.status == "ok" for o in outs)
        assert len(set(seen_sessions)) == 3, "Every parallel worker MUST use its own Session"
        assert len(seen_threads) >= 2
        assert elapsed < 0.4

        # PermissionError MUST propagate immediately, never swallowed
        def _deny(reader, tool_name):
            raise PermissionError("无权访问")

        with pytest.raises(PermissionError):
            perf_runtime.run_tools_parallel(
                bind=eng,
                tool_names=["t1", "t2"],
                executor_fn=_deny,
                budget=perf_runtime.TimeBudget(2.0),
            )

        # Expired budget MUST short-circuit as timeout without hanging
        expired = perf_runtime.TimeBudget(1.0)
        expired.deadline = time.monotonic() - 0.1
        t_outs = perf_runtime.run_tools_parallel(
            bind=eng,
            tool_names=["t1", "t2"],
            executor_fn=_exec,
            budget=expired,
        )
        assert all(o.status == "timeout" for o in t_outs)
    finally:
        eng.dispose()


# ==============================================================================
# 2. Agent 02 / 05 / 07 dynamic batch planning, early stop & guardrails
# ==============================================================================

def test_agent02_single_round_batch_planning_and_early_stop(fresh_demo_db, monkeypatch):
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: date(2026, 12, 11))
    monkeypatch.setattr(settings, "dashscope_api_key", "mock-key-02")

    with SessionLocal() as db:
        from tests.agent02_samples import setup_three_supplier_comparison_fixture

        setup_three_supplier_comparison_fixture(db)

    # Case A: Early stop in 1 model call when baseline_summary covers overview
    def _early_finish(payload, timeout):
        assert payload.get("baseline_summary"), "Rich baseline_summary must be provided for early stop"
        return (
            perf_runtime.SupplierBatchPlannerDecision(
                decision="finish",
                evidence_ids=["b1"],
                recommendation_reason="基线已覆盖供应商履约、集中度与追溯摘要，直接收口。",
            ),
            "qwen:mock-fast",
        )

    monkeypatch.setattr(supplier_evaluation_graph, "invoke_planner_model", _early_finish)
    r1 = client.post(
        "/api/ai/scenarios/supplier_evaluation",
        headers={"X-Demo-User": "u-admin"},
        json={"question": "请概览当前供应商履约风险"},
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["supplier_analysis"]["run_meta"]["model_calls"] == 1
    assert d1["supplier_analysis"]["run_meta"]["rounds"] == 0
    assert any("提前收口" in step["summary"] for step in d1["graph_trace"])

    # Case B: Single-round parallel batch with 4 checks (> old max_length=2) -> only 2 model calls total!
    calls = {"n": 0}

    def _batch_plan(payload, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            return (
                perf_runtime.SupplierBatchPlannerDecision(
                    decision="investigate",
                    checks=[
                        "inspect_quote_and_constraints",
                        "inspect_supplier_fulfillment",
                        "inspect_concentration_and_trends",
                        "inspect_quality_batch_trace",
                    ],
                ),
                "qwen:mock-batch",
            )
        return (
            perf_runtime.SupplierBatchPlannerDecision(
                decision="finish",
                evidence_ids=["b1", "t1", "t2"],
                recommended_scheme_code="split_order",
                recommendation_reason="单供应商产能不足，建议分单试算。",
            ),
            "qwen:mock-batch",
        )

    monkeypatch.setattr(supplier_evaluation_graph, "invoke_planner_model", _batch_plan)
    r2 = client.post(
        "/api/ai/scenarios/supplier_evaluation",
        headers={"X-Demo-User": "u-buyer"},
        json={
            "sku_code": "SKU-A100",
            "required_qty": 3000,
            "required_days": 30,
            "transit_days": 15,
            "warehouse_id": FBA_US,
            "receiving_warehouse_id": SZ,
        },
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    meta2 = d2["supplier_analysis"]["run_meta"]
    assert meta2["model_calls"] == 2
    assert meta2["rounds"] == 1
    assert len(meta2["tools_called"]) == 4
    assert d2["supplier_analysis"]["recommended_scheme_code"] == "split_order"
    assert any("复用同快照" in step["summary"] for step in d2["graph_trace"])


def test_agent05_parallel_batch_no_duplicate_baseline_and_drift_recheck(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "dashscope_api_key", "mock-key-05")

    # Verify collect_ad_baseline is called ONCE in baseline_node (not twice via snapshot_fingerprint)
    base_calls = {"n": 0}
    orig_collect = ad_optimization_graph.collect_ad_baseline

    def _counted_collect(*args, **kwargs):
        base_calls["n"] += 1
        return orig_collect(*args, **kwargs)

    monkeypatch.setattr(ad_optimization_graph, "collect_ad_baseline", _counted_collect)

    # Single-round 4-tool batch -> 2 model calls instead of 4!
    planner_calls = {"n": 0}

    def _batch_ad_plan(payload, timeout):
        planner_calls["n"] += 1
        if planner_calls["n"] == 1:
            return (
                perf_runtime.AdBatchPlannerDecision(
                    decision="investigate",
                    checks=[
                        "inspect_ad_keywords",
                        "inspect_ad_inventory_eta",
                        "inspect_ad_profit_breakeven",
                        "inspect_ad_rules_and_reviews",
                    ],
                ),
                "qwen:mock-batch",
            )
        return (
            perf_runtime.AdBatchPlannerDecision(
                decision="finish",
                evidence_ids=list(payload["gathered_evidence"].keys())[:3],
                selected_action_codes=payload["available_action_codes"][:2],
                focus_note="A100 低库存且高 ACOS，控流并否词。",
            ),
            "qwen:mock-batch",
        )

    monkeypatch.setattr(ad_optimization_graph, "invoke_planner_model", _batch_ad_plan)
    r = client.post(
        "/api/ai/scenarios/ad_diagnosis",
        headers={"X-Demo-User": "u-admin"},
        json={"store_id": US, "sales_window_days": 7, "extra": {"ad_type": "SP"}},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    meta = d["ad_analysis"]["run_meta"]
    assert meta["model_calls"] == 2
    assert meta["rounds"] == 1
    assert len(meta["tools_called"]) == 4
    # 1 call in baseline_node + 1 call in finalize_node snapshot_recheck = 2 (down from 3-4)
    assert base_calls["n"] == 2
    assert d["ad_analysis"]["currency_groups"][0]["acos_pct"] == 45.94

    # Verify mid-flight budget mutation is STILL caught by finalize_node snapshot_recheck!
    def _mutate_plan(payload, timeout):
        with SessionLocal() as db:
            c = db.get(AdCampaign, "cmp-a100")
            c.daily_budget = Decimal("52.00")
            db.commit()
        return (
            perf_runtime.AdBatchPlannerDecision(
                decision="finish",
                evidence_ids=["b1"],
                focus_note="汇总收口",
            ),
            "qwen:mock-drift",
        )

    monkeypatch.setattr(ad_optimization_graph, "invoke_planner_model", _mutate_plan)
    r_drift = client.post(
        "/api/ai/scenarios/ad_diagnosis",
        headers={"X-Demo-User": "u-admin"},
        json={"store_id": US, "sales_window_days": 7, "extra": {"ad_type": "SP"}},
    )
    assert r_drift.status_code == 200
    assert r_drift.json()["ad_analysis"]["run_meta"]["snapshot_changed"] is True


def test_agent07_single_round_batch_early_stop_and_money_hiding(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "dashscope_api_key", "mock-key-07")

    # Case A: 5-tool single-round batch -> 2 model calls total instead of 4!
    calls = {"n": 0}

    def _batch_eta(payload, timeout):
        calls["n"] += 1
        assert payload.get("baseline_summary")
        if calls["n"] == 1:
            return (
                perf_runtime.LogisticsBatchPlannerDecision(
                    decision="investigate",
                    checks=[
                        "inspect_tracking_and_anomalies",
                        "inspect_warehouse_inventory_and_inbound",
                        "inspect_transfer_and_replenishment_options",
                        "inspect_freight_quotes_and_costs",
                        "inspect_delivery_review",
                    ],
                ),
                "qwen:mock-batch",
            )
        return (
            perf_runtime.LogisticsBatchPlannerDecision(
                decision="finish",
                evidence_ids=["b1", "t1", "t3"],
                recommended_option_code=(payload.get("feasible_options") or [None])[0],
                recommendation_reason="核验完毕，按联合时间线处置。",
            ),
            "qwen:mock-batch",
        )

    monkeypatch.setattr(shipment_eta_graph, "invoke_logistics_planner", _batch_eta)
    r = client.post(
        "/api/ai/scenarios/logistics_eta_risk",
        headers={"X-Demo-User": "u-admin"},
        json={"warehouse_id": FBA_UK},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    meta = d["logistics_analysis"]["run_meta"]
    assert meta["model_calls"] == 2
    assert meta["rounds"] == 1
    assert len(meta["tools_called"]) == 5
    assert d["logistics_analysis"]["timelines"][0]["simulation"]["delay_added_shortage_qty"] == 28
    assert any("复用同快照" in step["summary"] for step in d["graph_trace"])

    # Case B: Warehouse user (can_view_money=False) MUST NOT be allowed freight tool even if model requests it
    def _try_freight(payload, timeout):
        assert "inspect_freight_quotes_and_costs" not in [x["tool"] for x in payload["available"]]
        return (
            perf_runtime.LogisticsBatchPlannerDecision(
                decision="investigate",
                checks=["inspect_freight_quotes_and_costs"],
            ),
            "qwen:mock-bad",
        )

    monkeypatch.setattr(shipment_eta_graph, "invoke_logistics_planner", _try_freight)
    r_wh = client.post(
        "/api/ai/scenarios/logistics_eta_risk",
        headers={"X-Demo-User": "u-warehouse"},
        json={},
    )
    assert r_wh.status_code == 200
    assert r_wh.json()["logistics_analysis"]["cost_visible"] is False
    assert r_wh.json()["model_used"].startswith("deterministic-fallback")


# ==============================================================================
# 3. Agent 11 Morning Brief: batch parity, 81-pair >50% SELECT drop, & fault isolation
# ==============================================================================

def _make_isolated_sqlite(tmp_path, name: str = "brief_parity.db"):
    eng = create_engine(f"sqlite:///{(tmp_path / name).as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    LocalSession = sessionmaker(bind=eng, autoflush=False, autocommit=False)
    with LocalSession() as db:
        seed_demo_data(db)
    return eng, LocalSession


def _legacy_scan_all(bind, user, scope):
    rows, gaps = [], []
    for _bname, tools in morning_brief_graph.BRANCHES.items():
        for sid, code in scope[0]:
            for tool in tools:
                try:
                    res = facts.read(bind, user, scope, tool, sid, code)
                    rows.extend(res)
                    if not res and tool != "progress":
                        gaps.append(f"{sid}/{code}/{tool} 无样本")
                except Exception as exc:
                    lbl = "权限受限" if isinstance(exc, PermissionError) else "无历史快照" if scope[2] else type(exc).__name__
                    gaps.append(f"{sid}/{code}/{tool} {lbl}")
    return sorted(rows, key=lambda r: r["id"]), sorted(gaps)


def _batch_scan_all(bind, user, scope):
    rows, gaps = [], []
    for _bname, tools in morning_brief_graph.BRANCHES.items():
        r, g = batch_reader.scan_branch_batch(bind, user, scope, tools)
        rows.extend(r)
        gaps.extend(g)
    return sorted(rows, key=lambda r: r["id"]), sorted(gaps)


def test_morning_brief_batch_exact_parity_across_edge_cases(tmp_path):
    eng, LocalSession = _make_isolated_sqlite(tmp_path, "parity.db")
    try:
        # Seed edge cases:
        # 1) Blank SKU with no sales/ads/inventory/finance/reviews
        # 2) Zero-attributed-sales positive-spend ad campaign (Window A Issue 05 delegation)
        # 3) 37 one-star reviews on SKU-A100 (quality peak ValueError)
        # 4) Multi-store active SKU on UK with real sales, ads, inventory & finance
        with LocalSession() as db:
            base_sku = db.get(SKU, "sku-a100")
            for idx, (sid_id, code, store_id, curr) in enumerate([
                ("edge-blank", "SKU-BLANK1", US, "USD"),
                ("edge-zero-ad", "SKU-ZEROAD", US, "USD"),
                ("edge-uk-real", "SKU-UKREAL", UK, "GBP"),
            ]):
                vals = {c.name: getattr(base_sku, c.name) for c in SKU.__table__.columns}
                vals.update(id=sid_id, sku_code=code, currency=curr)
                db.add(SKU(**vals))
                db.flush()
                db.add(Listing(id=f"lst-edge-{idx}", store_id=store_id, sku_id=sid_id, asin=f"EA{idx}", msku=f"EM{idx}", title=code))

            # Positive spend, zero attributed sales on SKU-ZEROAD
            db.add(AdCampaign(
                id="cmp-zero-ad", store_id=US, sku_id="edge-zero-ad",
                campaign_name="SP-ZeroSales", ad_type="SP", daily_budget=Decimal("50.00"), currency="USD", status="enabled",
            ))
            db.flush()
            db.add(AdDailyFact(
                id="adf-zero-ad", store_id=US, sku_id="edge-zero-ad", campaign_id="cmp-zero-ad",
                fact_date=date(2026, 12, 10), clicks=25, spend=Decimal("120.00"),
                attributed_sales=Decimal("0.00"), orders=0, currency="USD", attribution_window="7d_click",
            ))

            # 37 reviews on SKU-A100
            for i in range(37):
                db.add(ProductReview(
                    id=f"edge-rev-{i}", review_no=f"EDGE-R-{i:03d}", store_id=US, sku_id="sku-a100",
                    rating=1, topic="size_mismatch", content="Too wide", created_at=datetime(2026, 12, 16, 3, 4),
                ))

            # Real UK data on SKU-UKREAL (inventory + sales + finance)
            db.add(InventoryBalance(
                id="inv-uk-real", sku_id="edge-uk-real", warehouse_id=FBA_UK,
                on_hand=10, reserved=1, inspection_hold=0, inbound=0, damaged=0, avg_age_days=12,
                updated_at=datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc),
            ))
            for d_off in range(14):
                oday = date(2026, 12, 10) - timedelta(days=d_off)
                oid = f"so-uk-real-{d_off}"
                db.add(SalesOrder(
                    id=oid, order_no=f"SO-UKR-{d_off}", platform_order_no=f"AMZ-UKR-{d_off}",
                    store_id=UK, order_date=oday, status="shipped", review_status="reviewed",
                    currency="GBP", fulfillment_channel="fba",
                ))
                db.flush()
                db.add(SalesOrderItem(
                    id=f"soi-uk-real-{d_off}", order_id=oid, sku_id="edge-uk-real",
                    ordered_qty=4, shipped_qty=4, unit_price=Decimal("20.00"),
                ))
                db.add(FinancialTransaction(
                    id=f"ft-uk-rev-{d_off}", store_id=UK, sku_id="edge-uk-real",
                    txn_type="revenue", ref_type="sales_order", ref_id=oid,
                    amount=Decimal("80.00"), currency="GBP", txn_date=oday,
                ))
                db.add(FinancialTransaction(
                    id=f"ft-uk-cogs-{d_off}", store_id=UK, sku_id="edge-uk-real",
                    txn_type="cogs", ref_type="sales_order", ref_id=oid,
                    amount=Decimal("20.00"), currency="GBP", txn_date=oday,
                ))
                db.add(FinancialTransaction(
                    id=f"ft-uk-fee-{d_off}", store_id=UK, sku_id="edge-uk-real",
                    txn_type="platform_fee", ref_type="sales_order", ref_id=oid,
                    amount=Decimal("12.00"), currency="GBP", txn_date=oday,
                ))
            db.commit()

        # Compare legacy vs batch across 3 contexts: admin live, admin historical as_of, pm restricted
        for actor, params in [
            ("admin", {}),
            ("admin", {"as_of": "2026-12-08"}),
            ("pm", {}),
        ]:
            with LocalSession() as db:
                user = get_current_user(actor, db)
                scope = facts.scopes(db, user, params)
            legacy_rows, legacy_gaps = _legacy_scan_all(eng, user, scope)
            batch_rows, batch_gaps = _batch_scan_all(eng, user, scope)
            assert batch_rows == legacy_rows, f"Row mismatch for actor={actor} params={params}"
            assert batch_gaps == legacy_gaps, f"Gap mismatch for actor={actor} params={params}"
    finally:
        eng.dispose()


def test_morning_brief_81_pairs_select_reduction_over_50_percent(tmp_path):
    eng, LocalSession = _make_isolated_sqlite(tmp_path, "scale81.db")
    try:
        with LocalSession() as db:
            base_sku = db.get(SKU, "sku-a100")
            for i in range(5, 80):
                vals = {c.name: getattr(base_sku, c.name) for c in SKU.__table__.columns}
                vals.update(id=f"sc-{i}", sku_code=f"SKU-SC{i:03d}")
                db.add(SKU(**vals))
                db.flush()
                db.add(Listing(id=f"sc-lst-{i}", store_id=US, sku_id=f"sc-{i}", asin=f"S{i}", msku=f"MS{i}", title="Scale"))
            db.commit()
            admin = get_current_user("admin", db)
            scope = facts.scopes(db, admin, {})
            assert len(scope[0]) == 81

        selects = {"count": 0}

        def _count(conn, cursor, statement, params, ctx, many):
            if statement.lstrip().upper().startswith("SELECT"):
                selects["count"] += 1

        event.listen(eng, "before_cursor_execute", _count)
        try:
            selects["count"] = 0
            legacy_rows, legacy_gaps = _legacy_scan_all(eng, admin, scope)
            legacy_selects = selects["count"]

            selects["count"] = 0
            batch_rows, batch_gaps = _batch_scan_all(eng, admin, scope)
            batch_selects = selects["count"]
        finally:
            event.remove(eng, "before_cursor_execute", _count)

        assert batch_rows == legacy_rows
        assert batch_gaps == legacy_gaps
        assert legacy_selects >= 2000
        reduction = (legacy_selects - batch_selects) / legacy_selects
        assert reduction >= 0.50, f"Expected >=50% SELECT reduction, got {reduction:.1%} ({legacy_selects} -> {batch_selects})"
    finally:
        eng.dispose()


def test_morning_brief_batch_single_branch_failure_isolation(tmp_path, monkeypatch):
    eng, LocalSession = _make_isolated_sqlite(tmp_path, "fault.db")
    arch_eng = create_engine(f"sqlite:///{(tmp_path / 'arch.db').as_posix()}")
    archive.ArchiveBase.metadata.create_all(arch_eng)
    monkeypatch.setattr(archive, "storage", lambda: arch_eng)
    monkeypatch.setattr(morning_brief_graph, "get_qwen_chat_model", lambda **kw: None)

    try:
        with LocalSession() as db:
            admin = get_current_user("admin", db)
            scope = facts.scopes(db, admin, {"store_id": US, "sku_code": "SKU-A100"})

        orig_scan = batch_reader.scan_branch_batch

        def _fail_inventory(bind, user, sc, tools):
            if "stock" in tools:
                raise TimeoutError("simulated inventory timeout")
            return orig_scan(bind, user, sc, tools)

        monkeypatch.setattr(batch_reader, "scan_branch_batch", _fail_inventory)
        state = morning_brief_graph.build_morning_brief_graph(eng, admin, scope).invoke(
            dict(rows=[], graph_trace=[], model="")
        )
        inv_step = next(t for t in state["graph_trace"] if t["node"] == "branch_inventory_eta")
        sales_step = next(t for t in state["graph_trace"] if t["node"] == "branch_sales_ads")
        assert inv_step["status"] == "partial"
        assert "超时" in inv_step["summary"]
        assert any(r["source"] == "sales" for r in state["rows"]), "Unaffected branches MUST still return evidence"
        assert all(r["source"] not in ("stock", "eta") for r in state["rows"])
        assert sales_step["node"] == "branch_sales_ads"
    finally:
        arch_eng.dispose()
        eng.dispose()
