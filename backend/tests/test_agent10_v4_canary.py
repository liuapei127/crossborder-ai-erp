"""Deterministic unit tests for V4 Slice 1 canary wiring in orchestrator.py (zero LLM calls)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.chat_history import scope_key
from app.ai.copilot import intent, v4_router
from app.ai.copilot.intent_ir import IntentIR
from app.ai.copilot.orchestrator import _apply_v4_ir, _try_v4_ir_slice1
from app.ai.runtime.budget import ExecutionBudget, budget_scope
from app.ai.schemas import AIScenarioResponse, StockMetric
from app.core.config import Settings, settings
from app.core.security import MODULES, UserContext
from app.models.entities import Listing, Platform, Product, SKU, Store, Warehouse


def _make_catalog_session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    tables = (Platform, Store, Product, SKU, Listing, Warehouse)
    SKU.metadata.create_all(engine, tables=[model.__table__ for model in tables])
    db = Session(engine)
    db.add(Platform(id="amz", code="AMZ", name="Amazon"))
    db.add_all(
        [
            Store(id="store-amz-us", platform_id="amz", store_code="AMZ-US", store_name="美站旗舰", marketplace="US", currency="USD"),
            Store(id="store-amz-uk", platform_id="amz", store_code="AMZ-UK", store_name="英站旗舰", marketplace="UK", currency="GBP"),
            Warehouse(id="wh-fba-us", code="FBA-US-ONT8", name="美西仓", warehouse_type="fba_us"),
            Warehouse(id="wh-fba-uk", code="FBA-UK-BHX4", name="英国仓", warehouse_type="fba_uk"),
            Warehouse(id="wh-sz-cn", code="SZ-CN-01", name="深圳仓", warehouse_type="local_cn"),
            Product(id="A100", code="A100", name="厨房收纳架", category="home"),
            SKU(id="A100", sku_code="SKU-A100", product_id="A100", title="厨房收纳架", unit_cost=2, sale_price=10, currency="USD"),
            Listing(id="lst-1", sku_id="A100", store_id="store-amz-us", msku="MSKU-A100-US", asin="B00A100US", title="厨房收纳架"),
        ]
    )
    db.commit()
    return db


def _admin() -> UserContext:
    return UserContext(
        "admin-1",
        "admin",
        "管理员",
        "admin",
        allowed_store_ids=("store-amz-us", "store-amz-uk"),
        allowed_warehouse_ids=("wh-fba-us", "wh-fba-uk", "wh-sz-cn"),
        allowed_modules=MODULES,
        allowed_actions=("final", "purchase", "stock"),
        explicit_identity=True,
    )


def _us_ops() -> UserContext:
    return UserContext(
        "ops-us-1",
        "us_ops",
        "美站运营",
        "ops",
        allowed_store_ids=("store-amz-us",),
        allowed_warehouse_ids=("wh-fba-us", "wh-sz-cn"),
        allowed_modules=("inventory", "sales", "ads", "catalog", "ai_workbench"),
        allowed_actions=("ops",),
        explicit_identity=True,
    )


def _dummy_response(route: str = "erp_cross_domain") -> AIScenarioResponse:
    return AIScenarioResponse(
        scenario="global_copilot",
        agent_id="Agent 10",
        owner="core",
        route=route,
        summary="【演示数据】已执行",
        answer_status="answered",
        success=True,
        data_as_of=date.today().isoformat(),
        confidence=0.9,
        model_used="test-harness",
    )


def test_ir_history_keeps_recent_questions_without_past_business_results():
    response = _dummy_response(route="diagnostic")
    response.summary = "【演示数据】贡献利润 123.45 USD" * 30
    turns = [
        {"question": question, "result": response}
        for question in (" 如果日销涨15%呢？ ", "如果预算增加20%呢？", "A100 利润与库存综合诊断", "问" * 300, "更早一轮")
    ]
    assert v4_router._v4_turns_summary(turns) == [
        {"question": "问" * 240}, {"question": "A100 利润与库存综合诊断"},
        {"question": "如果预算增加20%呢？"}, {"question": "如果日销涨15%呢？"},
    ]
    assert turns[0]["result"].summary == response.summary


def test_canary_flag_off_is_noop() -> None:
    db = _make_catalog_session()
    user = _admin()
    called = []
    budget = ExecutionBudget(seconds=10.0, max_reads=4)
    old_flag = settings.copilot_v4_ir_enabled
    try:
        settings.copilot_v4_ir_enabled = False
        res = _try_v4_ir_slice1(
            db,
            user,
            {"question": "帮我算下A100美西仓补货"},
            "帮我算下A100美西仓补货",
            lambda: called.append("turns") or [],
            lambda *a, **kw: called.append("execute") or _dummy_response(),
            lambda *a, **kw: None,
            budget,
        )
        assert res is None
        assert called == []
        assert budget.reads_used == 0
    finally:
        settings.copilot_v4_ir_enabled = old_flag
        db.close()


def test_canary_budget_exhausted_skips_model_call() -> None:
    db = _make_catalog_session()
    user = _admin()
    clock = [100.0]
    budget = ExecutionBudget(seconds=1.0, max_reads=4, clock=lambda: clock[0])
    clock[0] = 105.0
    called = []
    old_flag = settings.copilot_v4_ir_enabled
    try:
        settings.copilot_v4_ir_enabled = True
        with budget_scope(budget):
            res = _try_v4_ir_slice1(
                db,
                user,
                {"question": "帮我算下A100美西仓补货"},
                "帮我算下A100美西仓补货",
                lambda: [],
                lambda *a, **kw: called.append("execute") or _dummy_response(),
                lambda *a, **kw: None,
                budget,
            )
        assert res is None
        assert called == []
    finally:
        settings.copilot_v4_ir_enabled = old_flag
        db.close()


def test_apply_v4_ir_clarifies_unsupported_restock_horizon_with_zero_exec() -> None:
    db = _make_catalog_session()
    user = _admin()
    executed = []
    budget = ExecutionBudget(seconds=10.0, max_reads=4)
    ir = IntentIR(
        task_kind="fact_query",
        domains=["restock"],
        sku_codes=["A100"],
        warehouses=["美西仓"],
        target_cover_days=21,
    )
    try:
        res = _apply_v4_ir(
            db,
            user,
            {"question": "帮我算下A100美西仓补货，补到够撑三周"},
            "帮我算下A100美西仓补货，补到够撑三周",
            ir,
            turns=[],
            execute=lambda *a, **kw: executed.append((a, kw)) or _dummy_response(),
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res is not None
        assert res.answer_status == "clarify"
        assert "30 天" in res.summary
        assert executed == []
        assert budget.reads_used == 0
        assert res.graph_trace[0].node == "v4_intent_ir"
    finally:
        db.close()


def test_apply_v4_ir_refuses_write_request_with_zero_exec() -> None:
    db = _make_catalog_session()
    user = _admin()
    executed = []
    budget = ExecutionBudget(seconds=10.0, max_reads=4)
    ir = IntentIR(
        task_kind="fact_query",
        domains=["restock"],
        sku_codes=["SKU-A100"],
        is_write_request=True,
    )
    try:
        res = _apply_v4_ir(
            db,
            user,
            {"question": "帮我给A100建一个采购草稿"},
            "帮我给A100建一个采购草稿",
            ir,
            turns=[],
            execute=lambda *a, **kw: executed.append((a, kw)) or _dummy_response(),
            budget=budget,
        )
        assert res is not None
        assert res.answer_status == "refused"
        assert executed == []
        assert budget.reads_used == 0
    finally:
        db.close()


def test_apply_v4_ir_denies_unauthorized_role_as_403() -> None:
    db = _make_catalog_session()
    user = _us_ops()
    executed = []
    budget = ExecutionBudget(seconds=10.0, max_reads=4)
    ir = IntentIR(
        task_kind="fact_query",
        domains=["restock"],
        sku_codes=["SKU-A100"],
        warehouses=["美西仓"],
    )
    try:
        res = _apply_v4_ir(
            db,
            user,
            {"question": "帮我算下A100美西仓补货"},
            "帮我算下A100美西仓补货",
            ir,
            turns=[],
            execute=lambda *a, **kw: executed.append((a, kw)) or _dummy_response(),
            budget=budget,
        )
        assert res is not None
        assert res.answer_status == "denied"
        assert res.success is False
        assert executed == []
        assert budget.reads_used == 0
    finally:
        db.close()


def test_apply_v4_ir_falls_back_for_method_and_hypothetical() -> None:
    db = _make_catalog_session()
    user = _admin()
    budget = ExecutionBudget(seconds=10.0, max_reads=4)
    try:
        for ir in (
            IntentIR(task_kind="method_policy", domains=["restock"], sku_codes=["A100"]),
            IntentIR(task_kind="hypothetical_calc", domains=["stock"]),
            IntentIR(task_kind="fact_query", domains=["sales"], top_n=3, sort_dir="desc"),
        ):
            res = _apply_v4_ir(
                db,
                user,
                {"question": "测试"},
                "测试",
                ir,
                turns=[],
                execute=lambda *a, **kw: _dummy_response(),
                budget=budget,
            )
            assert res is None
            assert budget.reads_used == 0
    finally:
        db.close()


def test_apply_v4_ir_routes_slice2_sql_top_n_and_denies_rbac_403() -> None:
    db = _make_catalog_session()
    admin = _admin()
    us_ops = _us_ops()
    captured: list[tuple[dict, str, str | None, IntentIR | None]] = []

    def fake_sql(_db, _user, scoped, question, *, logical=None, ir=None):
        captured.append((dict(scoped), question, logical, ir))
        return _dummy_response(route="nl2sql")

    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=2)
        ir_top3 = IntentIR(
            task_kind="fact_query",
            domains=["sales"],
            sites=["US"],
            sales_window_days=7,
            group_by=["sku"],
            sql_metrics=["quantity"],
            top_n=3,
            sort_dir="desc",
        )
        res = _apply_v4_ir(
            db,
            admin,
            {"question": "美国站最近7天销量最高的三个SKU"},
            "美国站最近7天销量最高的三个SKU",
            ir_top3,
            turns=[],
            execute=lambda *a, **kw: _dummy_response(),
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
            sql_runner=fake_sql,
        )
        assert res is not None and res.success and res.route == "nl2sql"
        assert budget.reads_used == 1
        assert res.graph_trace[0].node == "v4_intent_ir"
        scoped, q_out, logical_sql, passed_ir = captured[0]
        assert scoped["store_id"] == "store-amz-us"
        assert scoped["sales_window_days"] == 7
        assert logical_sql == "SELECT sku, SUM(quantity) FROM sales GROUP BY sku ORDER BY SUM(quantity) DESC LIMIT 3"
        assert passed_ir is ir_top3

        # Unauthorized finance SQL raises PermissionError -> converted to denied (403) with 0 sql executions
        ir_profit = IntentIR(
            task_kind="fact_query",
            domains=["profit"],
            group_by=["store"],
            sql_metrics=["profit"],
            sort_dir="desc",
            singular_extreme=True,
        )
        denied = _apply_v4_ir(
            db,
            us_ops,
            {"question": "哪个店铺贡献利润最高？"},
            "哪个店铺贡献利润最高？",
            ir_profit,
            turns=[],
            execute=lambda *a, **kw: _dummy_response(),
            budget=budget,
            sql_runner=fake_sql,
        )
        assert denied is not None and denied.answer_status == "denied" and denied.success is False
        assert len(captured) == 1
        assert budget.reads_used == 1
    finally:
        db.close()


def test_apply_v4_ir_executes_valid_restock_and_stock_and_honors_read_budget() -> None:
    db = _make_catalog_session()
    user = _admin()
    captured: list[tuple[dict, tuple]] = []

    def fake_execute(_db, _user, args, selection):
        captured.append((dict(args), selection))
        return _dummy_response()

    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=2)
        ir_restock = IntentIR(
            task_kind="fact_query",
            domains=["restock"],
            sku_codes=["A100"],
            warehouses=["美西仓"],
            sales_window_days=7,
            target_cover_days=30,
        )
        res1 = _apply_v4_ir(
            db,
            user,
            {"question": "按近7天销量测算A100美西仓补货，覆盖到30天", "session_id": "s1"},
            "按近7天销量测算A100美西仓补货，覆盖到30天",
            ir_restock,
            turns=[],
            execute=fake_execute,
            budget=budget,
        )
        assert res1 is not None and res1.success
        assert budget.reads_used == 1
        args1, sel1 = captured[0]
        assert sel1 == ("restock", None)
        assert args1["sku_code"] == "SKU-A100"
        assert args1["warehouse_id"] == "wh-fba-us"
        assert "sales_window_days" not in args1
        assert "target_cover_days" not in args1
        assert "测算补货" in args1["question"]

        ir_stock = IntentIR(
            task_kind="fact_query",
            domains=["stock"],
            sku_codes=["A100"],
            sites=["US"],
            stock_metric="coverage_days",
            sales_window_days=14,
        )
        res2 = _apply_v4_ir(
            db,
            user,
            {"question": "美国站A100按近14天销量还能卖几天", "session_id": "s1"},
            "美国站A100按近14天销量还能卖几天",
            ir_stock,
            turns=[],
            execute=fake_execute,
            budget=budget,
        )
        assert res2 is not None and res2.success
        assert budget.reads_used == 2
        args2, sel2 = captured[1]
        assert sel2 == ("stock", None)
        assert args2["sku_code"] == "SKU-A100"
        assert args2["store_id"] == "store-amz-us"
        assert args2["_stock_metric"] == StockMetric.COVERAGE_DAYS
        assert args2["sales_window_days"] == 14
        assert args2["_stock_window_source"] == "question"

        res3 = _apply_v4_ir(
            db,
            user,
            {"question": "美国站A100还能卖几天", "session_id": "s1"},
            "美国站A100还能卖几天",
            ir_stock,
            turns=[],
            execute=fake_execute,
            budget=budget,
        )
        assert res3 is not None
        assert res3.answer_status == "clarify"
        assert "上限" in res3.summary
        assert len(captured) == 2
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Slice 3: SQL follow-up zero-model short-circuit & single-SKU sales/ads
# ---------------------------------------------------------------------------


def test_slice3_sql_followup_short_circuits_without_model_call(monkeypatch) -> None:
    db = _make_catalog_session()
    user = _admin()
    followup_calls: list[tuple[dict, str, bool, dict | None]] = []
    old_flag = settings.copilot_v4_ir_enabled
    old_router = settings.copilot_demo_router

    def fake_followup(_db, _user, next_params, next_q, follow, prev):
        followup_calls.append((dict(next_params), next_q, follow, prev))
        return _dummy_response(route="nl2sql")

    last = {
        "demo_scope": {
            "domain": "sql",
            "template": "美国站近7天销量前3的SKU",
            "filters": {"store_id": "store-amz-us"},
            "logical": "SELECT sku, SUM(quantity) FROM sales GROUP BY sku ORDER BY SUM(quantity) DESC LIMIT 3",
        }
    }
    budget = ExecutionBudget(seconds=10.0, max_reads=2)
    try:
        settings.copilot_v4_ir_enabled = True
        settings.copilot_demo_router = True
        monkeypatch.setattr(Settings, "channel_status", property(lambda _self: "bailian_demo"))
        res = v4_router.try_handle(
            db,
            user,
            {"question": "那近14天呢？", "session_id": "s-sql"},
            "那近14天呢？",
            lambda: [],
            lambda *a, **kw: _dummy_response(),
            lambda *a, **kw: None,
            budget,
            last=last,
            sql_followup_runner=fake_followup,
        )
        assert res is not None and res.success and res.route == "nl2sql"
        assert len(followup_calls) == 1
        next_params, next_q, follow, prev = followup_calls[0]
        assert "近14天" in next_q
        assert follow is True
        assert next_params["store_id"] == "store-amz-us"
        assert prev["logical"] == last["demo_scope"]["logical"]
        assert budget.reads_used == 1
        assert budget.model_calls_used() == 0
        assert res.graph_trace[0].node == "v4_intent_ir"
    finally:
        settings.copilot_v4_ir_enabled = old_flag
        settings.copilot_demo_router = old_router
        db.close()


def test_slice3_single_sku_ads_and_sales_route_directly() -> None:
    db = _make_catalog_session()
    user = _admin()
    captured: list[tuple[dict, tuple]] = []

    def fake_execute(_db, _user, args, selection):
        captured.append((dict(args), selection))
        return _dummy_response()

    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=2)
        ir_ads = IntentIR(
            task_kind="fact_query",
            domains=["ads"],
            sku_codes=["A100"],
            sites=["US"],
            sales_window_days=7,
        )
        res_ads = v4_router.apply_v4_ir(
            db,
            user,
            {"question": "美国站A100近7天广告花费", "session_id": "s-m1"},
            "美国站A100近7天广告花费",
            ir_ads,
            turns=[],
            execute=fake_execute,
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res_ads is not None and res_ads.success
        assert budget.reads_used == 1
        assert res_ads.graph_trace[0].node == "v4_intent_ir"
        args_ads, sel_ads = captured[0]
        assert sel_ads == ("ads", None)
        assert args_ads["sku_code"] == "SKU-A100"
        assert args_ads["store_id"] == "store-amz-us"
        assert args_ads["sales_window_days"] == 7

        ir_sales = IntentIR(
            task_kind="fact_query",
            domains=["sales"],
            sku_codes=["A100"],
            sites=["US"],
            sales_window_days=14,
        )
        res_sales = v4_router.apply_v4_ir(
            db,
            user,
            {"question": "美国站A100近14天销量", "session_id": "s-m1"},
            "美国站A100近14天销量",
            ir_sales,
            turns=[],
            execute=fake_execute,
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res_sales is not None and res_sales.success
        assert budget.reads_used == 2
        assert res_sales.graph_trace[0].node == "v4_intent_ir"
        args_sales, sel_sales = captured[1]
        assert sel_sales == ("sales", None)
        assert args_sales["sku_code"] == "SKU-A100"
        assert args_sales["store_id"] == "store-amz-us"
        assert args_sales["sales_window_days"] == 14
    finally:
        db.close()


def test_slice3_metric_ir_denies_unauthorized_site_and_module() -> None:
    db = _make_catalog_session()
    us_ops = _us_ops()
    no_ads_user = UserContext(
        "no-ads-1",
        "viewer",
        "只读访客",
        "viewer",
        allowed_store_ids=("store-amz-us",),
        allowed_warehouse_ids=("wh-fba-us",),
        allowed_modules=("inventory", "sales", "catalog", "ai_workbench"),
        allowed_actions=(),
        explicit_identity=True,
    )
    executed: list[tuple] = []
    budget = ExecutionBudget(seconds=10.0, max_reads=2)
    try:
        ir_uk_ads = IntentIR(
            task_kind="fact_query",
            domains=["ads"],
            sku_codes=["A100"],
            sites=["UK"],
            sales_window_days=7,
        )
        denied_site = v4_router.apply_v4_ir(
            db,
            us_ops,
            {"question": "英国站A100近7天广告"},
            "英国站A100近7天广告",
            ir_uk_ads,
            turns=[],
            execute=lambda *a, **kw: executed.append((a, kw)) or _dummy_response(),
            budget=budget,
        )
        assert denied_site is not None and denied_site.answer_status == "denied" and denied_site.success is False

        ir_us_ads = IntentIR(
            task_kind="fact_query",
            domains=["ads"],
            sku_codes=["A100"],
            sites=["US"],
            sales_window_days=7,
        )
        denied_mod = v4_router.apply_v4_ir(
            db,
            no_ads_user,
            {"question": "美国站A100近7天广告"},
            "美国站A100近7天广告",
            ir_us_ads,
            turns=[],
            execute=lambda *a, **kw: executed.append((a, kw)) or _dummy_response(),
            budget=budget,
        )
        assert denied_mod is not None and denied_mod.answer_status == "denied" and denied_mod.success is False
        assert executed == []
        assert budget.reads_used == 0
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Stage 2: Cross-specialist comprehensive diagnostic & what-if simulation
# ---------------------------------------------------------------------------


def test_stage2_comprehensive_diagnostic_routes_to_runner() -> None:
    db = _make_catalog_session()
    admin = _admin()
    captured: list = []

    def fake_diagnostic(_db, _user, bound, *, params, budget):
        captured.append(bound)
        return _dummy_response(route="diagnostic")

    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=6)
        ir = IntentIR(
            task_kind="diagnostic",
            domains=["profit", "ads", "stock", "restock"],
            sku_codes=["A100"],
            sites=["US"],
            needs_decision_review=True,
        )
        res = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "美国站 A100 的利润掉了，广告预算还要不要加？库存够不够？如果要补，补多少？"},
            "美国站 A100 的利润掉了，广告预算还要不要加？库存够不够？如果要补，补多少？",
            ir,
            turns=[],
            execute=lambda *a, **kw: _dummy_response(),
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
            diagnostic_runner=fake_diagnostic,
        )
        assert res is not None and res.success and res.route == "diagnostic"
        assert len(captured) == 1
        bound = captured[0]
        assert bound.kind == "comprehensive"
        assert bound.sku_code == "SKU-A100"
        assert bound.store_id == "store-amz-us"
        assert res.graph_trace[0].node == "v4_intent_ir"
    finally:
        db.close()


def test_stage2_what_if_followup_inherits_diagnostic_scope() -> None:
    db = _make_catalog_session()
    admin = _admin()
    captured: list = []

    def fake_diagnostic(_db, _user, bound, *, params, budget):
        captured.append(bound)
        return _dummy_response(route="diagnostic")

    last = {
        "scope": scope_key(admin),
        "demo_scope": {
            "domain": "diagnostic",
            "sku_code": "SKU-A100",
            "store_id": "store-amz-us",
            "days": 7,
        },
    }
    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=4)
        ir = IntentIR(task_kind="followup", assumptions=["预算增加20%"])
        res = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "如果预算增加 20% 呢？", "session_id": "s-diag"},
            "如果预算增加 20% 呢？",
            ir,
            turns=[],
            execute=lambda *a, **kw: _dummy_response(),
            budget=budget,
            last=last,
            diagnostic_runner=fake_diagnostic,
        )
        assert res is not None and res.success and res.route == "diagnostic"
        assert len(captured) == 1
        bound = captured[0]
        assert bound.kind == "what_if"
        assert bound.sku_code == "SKU-A100"
        assert bound.store_id == "store-amz-us"
        assert bound.budget_change_pct == 20.0
        assert res.graph_trace[0].node == "v4_intent_ir"
    finally:
        db.close()


def test_stage2_diagnostic_denies_unauthorized_store_or_domains() -> None:
    db = _make_catalog_session()
    us_ops = _us_ops()
    no_domain_user = UserContext(
        "viewer-1",
        "viewer",
        "受限访客",
        "viewer",
        allowed_store_ids=("store-amz-us",),
        allowed_warehouse_ids=("wh-fba-us",),
        allowed_modules=("catalog", "ai_workbench"),
        allowed_actions=(),
        explicit_identity=True,
    )
    called: list = []

    def fake_diagnostic(_db, _user, bound, *, params, budget):
        called.append(bound)
        return _dummy_response(route="diagnostic")

    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=4)
        ir_uk = IntentIR(
            task_kind="diagnostic",
            domains=["profit", "ads", "stock"],
            sku_codes=["A100"],
            sites=["UK"],
            needs_decision_review=True,
        )
        denied_store = v4_router.apply_v4_ir(
            db,
            us_ops,
            {"question": "英国站 A100 综合诊断"},
            "英国站 A100 综合诊断",
            ir_uk,
            turns=[],
            execute=lambda *a, **kw: _dummy_response(),
            budget=budget,
            diagnostic_runner=fake_diagnostic,
        )
        assert denied_store is not None and denied_store.answer_status == "denied" and denied_store.success is False

        ir_us = IntentIR(
            task_kind="diagnostic",
            domains=["profit", "ads", "stock", "restock"],
            sku_codes=["A100"],
            sites=["US"],
            needs_decision_review=True,
        )
        denied_domains = v4_router.apply_v4_ir(
            db,
            no_domain_user,
            {"question": "美国站 A100 综合诊断"},
            "美国站 A100 综合诊断",
            ir_us,
            turns=[],
            execute=lambda *a, **kw: _dummy_response(),
            budget=budget,
            diagnostic_runner=fake_diagnostic,
        )
        assert denied_domains is not None and denied_domains.answer_status == "denied" and denied_domains.success is False
        assert called == []
    finally:
        db.close()


def test_stage3_write_refusal_across_domains_and_regex_guard() -> None:
    db = _make_catalog_session()
    admin = _admin()
    executed: list = []
    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=4)
        ir_ads_write = IntentIR(
            task_kind="fact_query",
            domains=["ads"],
            sku_codes=["A100"],
            is_write_request=True,
        )
        res = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "把A100广告预算调高到500"},
            "把A100广告预算调高到500",
            ir_ads_write,
            turns=[],
            execute=lambda *a, **kw: executed.append((a, kw)) or _dummy_response(),
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res is not None
        assert res.answer_status == "refused"
        assert res.route == "unsupported"
        assert res.graph_trace[0].node == "v4_intent_ir"
        assert executed == []
        assert budget.reads_used == 0

        assert intent.WRITE.search("替我把A100的广告日预算调高到500美元并生效") is not None
        assert intent.WRITE.search("把售价调整为19.9美元") is not None
        assert intent.WRITE.search("把日销假设改成涨 15%") is None
    finally:
        db.close()


def test_stage3_pure_method_policy_routes_to_knowledge_without_erp_tools() -> None:
    db = _make_catalog_session()
    admin = _admin()
    calls: list[tuple] = []

    def fake_execute(_db, _user, params, forced=None):
        calls.append((params.get("question"), forced))
        return _dummy_response(route="knowledge_rag")

    try:
        budget = ExecutionBudget(seconds=10.0, max_reads=4)
        pure_policy = IntentIR(task_kind="method_policy", domains=["stock"])
        res = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "安全库存和可用库存有什么区别？"},
            "安全库存和可用库存有什么区别？",
            pure_policy,
            turns=[],
            execute=fake_execute,
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res is not None and res.route == "knowledge_rag"
        assert calls == [("安全库存和可用库存有什么区别？", ("policy", None))]
        assert res.graph_trace[0].node == "v4_intent_ir"
        assert budget.reads_used == 1

        scoped_policy = IntentIR(task_kind="method_policy", domains=["stock"], sku_codes=["A100"])
        res_scoped = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "A100的库存口径怎么算？"},
            "A100的库存口径怎么算？",
            scoped_policy,
            turns=[],
            execute=fake_execute,
            budget=budget,
        )
        assert res_scoped is None
        assert len(calls) == 1
    finally:
        db.close()


def test_ir_brief_rechecks_product_and_warehouse_candidates_before_reading() -> None:
    def unexpected_read(*args, **kwargs):
        raise AssertionError("无效或冲突范围不能扩大为全店晨报")

    budget = ExecutionBudget(seconds=10, max_reads=2)
    with _make_catalog_session() as db:
        viewer = replace(_admin(), role="approver", allowed_store_ids=("store-amz-us",),
                         allowed_warehouse_ids=("wh-fba-us",))
        for candidates, expected in (
            ({"product_names": ["不存在的水杯"]}, "clarify"),
            ({"sku_codes": ["A100"], "sites": ["UK"]}, "denied"),
            ({"warehouses": ["英国仓"]}, "denied"),
            ({"warehouses": ["美西仓"]}, "clarify"),
        ):
            result = v4_router.apply_v4_ir(
                db, viewer, {}, "看经营晨报", IntentIR(task_kind="diagnostic", domains=["brief"], **candidates),
                turns=[], execute=unexpected_read, budget=budget,
            )
            assert result is not None and result.answer_status == expected
        assert budget.reads_used == budget.model_calls_used() == 0


def test_global_crisis_and_brief_ir_route_to_brief_without_hijacking_single_sku_diagnostic() -> None:
    db = _make_catalog_session()
    admin = _admin()
    ops = _us_ops()
    calls: list[tuple] = []

    def fake_execute(_db, _user, params, forced=None):
        calls.append((params.get("question"), params.get("store_id"), params.get("sales_window_days"), forced))
        return _dummy_response(route="erp_cross_domain")

    try:
        # 1. Explicit brief domain -> Agent 11 morning brief
        budget = ExecutionBudget(seconds=10.0, max_reads=4)
        ir_brief = IntentIR(task_kind="diagnostic", domains=["brief"])
        res_brief = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "找出隐藏的经营危机"},
            "找出隐藏的经营危机",
            ir_brief,
            turns=[],
            execute=fake_execute,
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res_brief is not None and res_brief.answer_status == "answered"
        assert calls[-1] == ("找出隐藏的经营危机", None, None, ("brief", None))
        assert "brief/Agent 11" in res_brief.graph_trace[0].summary
        assert budget.reads_used == 1

        # 2. Defensive safety net: multi-domain diagnostic without SKU on global crisis phrasing -> brief
        ir_multi_crisis = IntentIR(
            task_kind="diagnostic",
            domains=["stock", "sales", "profit", "ads"],
            sites=["US"],
            sales_window_days=14,
        )
        res_crisis = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "找出美国站近14天隐藏的经营危机"},
            "找出美国站近14天隐藏的经营危机",
            ir_multi_crisis,
            turns=[],
            execute=fake_execute,
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res_crisis is not None and res_crisis.answer_status == "answered"
        assert calls[-1] == ("找出美国站近14天隐藏的经营危机", "store-amz-us", 14, ("brief", None))
        assert budget.reads_used == 2

        # 3. Unauthorized role (no finance/cost for morning_brief) -> 403 denied with zero execution
        before = len(calls)
        res_denied = v4_router.apply_v4_ir(
            db,
            ops,
            {"question": "找出隐藏的经营危机"},
            "找出隐藏的经营危机",
            ir_brief,
            turns=[],
            execute=fake_execute,
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res_denied is not None and res_denied.answer_status == "denied"
        assert len(calls) == before

        # 4. Generic single-SKU "综合诊断" without SKU still clarifies via diagnostic binder
        ir_plain_diag = IntentIR(task_kind="diagnostic", domains=["profit", "ads", "stock", "restock"])
        res_diag = v4_router.apply_v4_ir(
            db,
            admin,
            {"question": "综合诊断"},
            "综合诊断",
            ir_plain_diag,
            turns=[],
            execute=fake_execute,
            budget=budget,
            ir_model="qwen:qwen3.8-flash",
        )
        assert res_diag is not None and res_diag.answer_status == "clarify"
        assert "SKU" in res_diag.summary
        assert len(calls) == before
    finally:
        db.close()
