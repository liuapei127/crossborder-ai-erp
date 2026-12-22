"""Deterministic unit tests for V4 Slice 1 canary wiring in orchestrator.py (zero LLM calls)."""
from __future__ import annotations

from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.copilot.intent_ir import IntentIR
from app.ai.copilot.orchestrator import _apply_v4_ir, _try_v4_ir_slice1
from app.ai.runtime.budget import ExecutionBudget, budget_scope
from app.ai.schemas import AIScenarioResponse, StockMetric
from app.core.config import settings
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
            IntentIR(task_kind="method_policy", domains=["restock"]),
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
