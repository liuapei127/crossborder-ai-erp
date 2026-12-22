"""Stage 2. SQLite catalog, real scheduled identities and a request-local registry. No LLM."""
from dataclasses import replace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai import chat_history, memory
from app.ai.copilot import diagnostic
from app.ai.copilot.diagnostic import bind_diagnostic_ir, run_diagnostic
from app.ai.copilot.intent_ir import IntentIR
from app.ai.registry import ToolRegistry
from app.ai.runtime.audit import tool_tracker_scope
from app.ai.runtime.budget import ExecutionBudget
from app.core.security import scheduled_user
from app.models.entities import Listing, Platform, Product, RolePermission, SKU, Store, User, Warehouse


US, UK = "store-amz-us", "store-amz-uk"
WEST, EAST = "wh-fba-us", "wh-fba-uk"
DOMAINS = ("profit", "ads", "stock", "restock")
PROFIT, ADS, STOCK, RESTOCK = (
    "get_profit_breakdown", "get_ad_metrics", "get_sku_inventory", "get_replenishment_calculation",
)


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        tables = (User, RolePermission, Platform, Store, Warehouse, Product, SKU, Listing)
        SKU.metadata.create_all(engine, tables=[t.__table__ for t in tables])
        with Session(engine) as session:
            session.add(Platform(id="amz", code="AMZ", name="Amazon"))
            for sid, site, currency, wid, code in [
                (US, "US", "USD", WEST, "FBA-US-ONT8"), (UK, "UK", "GBP", EAST, "FBA-UK-BHX4"),
            ]:
                session.add(Store(id=sid, store_code=site, store_name=site, platform_id="amz",
                                  marketplace=site, currency=currency))
                session.add(Warehouse(id=wid, code=code, name=code, warehouse_type="fba_" + site.lower()))
            for code, stores in [("A100", [US]), ("A300", [US, UK]), ("A400", [UK])]:
                session.add(Product(id=code, code=code, name=code, category="商品"))
                session.add(SKU(id=code, sku_code="SKU-" + code, title=code, product_id=code,
                                unit_cost=2, sale_price=8, currency="USD"))
                for sid in stores:
                    session.add(Listing(id=code + sid, store_id=sid, sku_id=code, asin=code, msku=code, title=code))
            for role, modules in [
                ("buyer", "inventory,ads,finance,procurement,catalog"),
                ("warehouse", "inventory,ads"), ("pm", "ai_workbench"), ("sales", "sales"),
            ]:
                session.add(RolePermission(role=role, title=role, allowed_modules=modules))
                session.add(User(id=role, role=role, username=role, display_name=role,
                                 allowed_store_ids=f"{US},{UK}", allowed_warehouse_ids=f"{WEST},{EAST}"))
            session.flush()
            yield session
    finally:
        engine.dispose()


@pytest.fixture
def buyer(db):
    return scheduled_user("buyer", db)


@pytest.fixture
def tools(monkeypatch):
    calls = []
    item = dict(sku_code="SKU-A100", store_id=US)
    data = {
        PROFIT: dict(items=[dict(**item, days=7, currency="USD", contribution_profit=60.85,
                                 prev_contribution_profit=416.22, comparable=True, as_of="2026-12-10",
                                 effects={"ad_spend": "-238.00", "refund": "-149.95", "revenue": "32.58"},
                                 recent_range="2026-12-04 ~ 2026-12-10", prev_range="2026-11-27 ~ 2026-12-03")]),
        ADS: dict(as_of="2026-12-09", date_range="2026-12-03 ~ 2026-12-09", sources=["V2.14 SB 周额分摊"],
                  items=[dict(**item, currency="USD", attribution_window="7d_click", spend="20", attributed_sales="80"),
                         dict(**item, currency="USD", attribution_window="7d_click", spend="10", attributed_sales="20")]),
        STOCK: dict(as_of="2026-12-10", business_day="2026-12-11", items=[
            dict(**item, warehouse_id=WEST, warehouse_code="FBA-US-ONT8", stock_pool="B_FBA",
                 available=18, cover_days=3.4, inbound=20, inbound_eta="2026-12-20",
                 recent_daily_sales=5.2857, sales_window_days=7, sales_through="2026-12-10"),
            dict(**item, warehouse_id="wh-sz-cn", warehouse_code="SZ-CN", stock_pool="A_LOCAL", available=600),
        ]),
        RESTOCK: dict(sku_code="SKU-A100", recommended_qty=210, data_as_of="2026-12-10",
                      demand_scope={"resolved": True}, blocks=[], currency="USD", estimated_amount=1932),
    }
    registry = ToolRegistry()
    for name in data:
        @registry.register(name=name, owner="test", domain="test", description="隔离只读结果")
        def read(*, db, user, _name=name, **kwargs):
            calls.append((_name, kwargs))
            value = data[_name]
            if isinstance(value, Exception):
                raise value
            return value(db) if callable(value) else value

    monkeypatch.setattr(diagnostic, "tool_registry", registry)
    return calls, data


def _bind(db, user, question="A100 综合诊断", *, last=None, params=None, **fields):
    ir = IntentIR(**{"task_kind": "diagnostic", "domains": list(DOMAINS), **fields})
    with tool_tracker_scope() as tracker:
        bound = bind_diagnostic_ir(db, user, ir, question=question, params=params or {}, last=last)
        assert tracker.total_calls == 0
    if bound.status != "ready":
        assert bound.sku_code is None and not bound.domains and not bound.sources
    return bound


def _last(user, **updates):
    fields = dict(domain="diagnostic", sku_code="SKU-A100", store_id=US, days=7, warehouse_id=WEST)
    return dict(scope=chat_history.scope_key(user), demo_scope={**fields, **updates})


def _run(db, user, bound, *, budget=None, params=None):
    return run_diagnostic(db, user, bound, params=params or {}, budget=budget or ExecutionBudget(seconds=30))


def test_comprehensive_binding_and_eligibility(db, buyer):
    request = _bind(db, buyer, domains=list(reversed(DOMAINS)))
    assert request.status == "ready" and request.kind == "comprehensive" and request.domains == DOMAINS
    assert (request.sku_code, request.store_id, request.sales_window_days) == ("SKU-A100", US, 7)
    assert request.sources["store_id"] == "catalog"
    assert _bind(db, buyer, "A300 综合诊断").status == "clarify"
    assert _bind(db, buyer, "英国站 A300 综合诊断", sites=["UK"]).store_id == UK
    assert _bind(db, buyer, "英国站 A100 综合诊断").status == "clarify"
    assert _bind(db, buyer, "综合诊断").status == "clarify"
    assert _bind(db, buyer, "A100 近7天综合诊断，目标覆盖30天").sales_window_days == 7
    assert _bind(db, buyer, "A100 综合诊断，目标是14天").status == "clarify"
    assert _bind(db, buyer, target_cover_days=45).status == "clarify"
    assert _bind(db, buyer, sales_window_days=21).status == "clarify"
    assert _bind(db, buyer, params={"sales_window_days": 7}, sales_window_days=14).status == "clarify"
    assert "只读" in _bind(None, None, is_write_request=True).clarify_message
    assert "secret" not in _bind(None, None, ambiguities=["secret"]).clarify_message
    with pytest.raises(PermissionError, match="跨模块"):
        _bind(db, scheduled_user("sales", db))


@pytest.mark.parametrize("fields", [
    dict(domains=["ads"]), dict(task_kind="method_policy"), dict(has_condition=True),
    dict(condition_threshold_days=0), dict(group_by=["sku"]), dict(top_n=2), dict(params={"query_mode": "nl2sql"}),
    dict(sku_codes=["A100", "A300"]), dict(filters=[dict(field="available", op="<", value=10)]),
])
def test_out_of_scope_requests_fall_back_without_reads(fields):
    assert _bind(None, None, **fields).status == "fallback"


def test_four_domain_read_has_evidence_red_line_and_review_links(db, buyer, tools):
    calls, _ = tools
    bound = _bind(db, buyer, "美国站 A100 美西仓综合诊断")
    budget = ExecutionBudget(seconds=30)
    with tool_tracker_scope() as tracker:
        answer = _run(db, buyer, bound, budget=budget)
    assert [key for key, _ in calls] == [PROFIT, ADS, STOCK, RESTOCK]
    assert budget.reads_used == tracker.total_calls == 4
    assert all(args["store_id"] == US and args["sku_code"] == "SKU-A100" for _, args in calls)
    assert calls[1][1]["metrics_only"] and calls[2][1]["sales_window_days"] == 7
    assert calls[3][1]["warehouse_id"] == WEST and "sales_window_days" not in calls[3][1]
    assert answer.answer_status == "answered" and answer.route == "diagnostic"
    assert answer.summary.startswith("【演示数据】建议暂缓加预算")
    assert "暂缓加预算" in answer.limitations[0]
    for text in ("60.85 USD", "-238.00 USD", "30.00%", "V2.14 SB 周额分摊", "2026-12-11", "7d_click", "210 件",
                 "未计入头程", "不重复扣减", "不等同于眼前断货空窗缺口"):
        assert text in answer.summary
    assert answer.findings[0].severity == "high"
    assert answer.recommendations[0].priority == "P0" and answer.recommendations[0].requires_approval
    assert answer.draft_ref is None
    assert {r.tab for r in answer.record_list.items} == {"profit", "campaigns", "balances", "restock"}
    assert "如果预算增加 20% 呢？" in answer.follow_up_questions
    for i, fact in enumerate(answer.evidence, 1):
        assert fact.evidence_id == f"E{i}" and fact.source_type == "domain_tool"
        assert fact.scope.startswith("SKU-A100@") and fact.as_of and fact.time_range
        assert fact.source_id and fact.metric and fact.value is not None and fact.unit and fact.calculation_note
        if fact.source_id in {ADS, PROFIT}:
            assert fact.currency == "USD"


def test_late_arrival_alone_blocks_expansion_and_unresolved_restock_is_not_zero(db, buyer, tools):
    _, data = tools
    data[STOCK]["items"][0].update(cover_days=8, available=40, recent_daily_sales=5)
    data[RESTOCK].update(blocks=["供应商停用"], demand_scope={"resolved": False})
    answer = _run(db, buyer, _bind(db, buyer))
    assert "暂缓加预算" in answer.summary and "缺口约 1.00 天" in answer.summary
    assert answer.answer_status == "partial" and "供应商停用" in answer.summary and "210 件" not in answer.summary
    assert all(e.source_id != RESTOCK for e in answer.evidence)


def test_ad_groups_and_foreign_scope_are_never_pooled(db, buyer, tools):
    _, data = tools
    first = data[ADS]["items"][0]
    data[ADS]["items"].extend([
        dict(first, currency="GBP", spend="4", attributed_sales="10"),
        dict(first, attribution_window="14d_click", spend="5", attributed_sales="10"),
        dict(first, store_id=UK, spend="999"), dict(first, sku_code="SKU-A400", spend="999"),
    ])
    result = _run(db, buyer, _bind(db, buyer, domains=["profit", "ads"]))
    assert sorted((e.currency, e.value) for e in result.evidence if e.metric == "ACOS") == [
        ("GBP", 40), ("USD", 30), ("USD", 50),
    ]
    assert "999" not in result.summary and "14d_click" in result.summary


@pytest.mark.parametrize("role,expected,tabs", [("warehouse", STOCK, {"balances"}), ("pm", PROFIT, set())])
def test_partial_authorization_never_reads_or_links_denied_domains(db, tools, role, expected, tabs):
    actor = scheduled_user(role, db)
    bound = _bind(db, actor)
    assert bound.domains == DOMAINS
    result = _run(db, actor, bound)
    assert [key for key, _ in tools[0]] == [expected]
    assert result.answer_status == "partial" and result.draft_ref is None
    assert len(result.missing_items) == 3 and set(result.missing_items) <= set(result.limitations)
    assert ({item.tab for item in result.record_list.items} if result.record_list else set()) == tabs
    assert all(e.source_id == expected for e in result.evidence)


@pytest.mark.parametrize("stop", ["time", "reads"])
def test_budget_stops_only_remaining_reads(db, buyer, tools, stop):
    calls, _ = tools
    budget = ExecutionBudget(seconds=10, max_reads=1 if stop == "reads" else 6,
                             clock=lambda: 11.0 if calls and stop == "time" else 0.0)
    result = _run(db, buyer, _bind(db, buyer), budget=budget)
    assert result.answer_status == "partial" and budget.reads_used == len(calls) == 1
    assert "60.85 USD" in result.summary and len(result.missing_items) == 3
    assert all(("时间预算" if stop == "time" else "读取次数") in gap for gap in result.missing_items)


def test_timeout_preserves_other_results_and_scope_change_aborts(db, buyer, tools):
    calls, data = tools
    data[ADS] = TimeoutError()
    result = _run(db, buyer, _bind(db, buyer))
    assert result.answer_status == "partial" and "广告投放" in result.missing_items[0]
    assert {e.source_id for e in result.evidence} == {PROFIT, STOCK, RESTOCK}
    calls.clear()

    def revoke(db):
        db.get(RolePermission, "buyer").allowed_modules = "inventory"
        db.flush()
        return {}

    data[PROFIT] = revoke
    with pytest.raises(PermissionError, match="授权已变化"):
        _run(db, buyer, _bind(db, buyer))
    assert len(calls) == 1


@pytest.mark.parametrize("q,budget,uplifts", [
    ("如果预算增加 20% 呢？", 20, (0, 10, 20)),
    ("预算下调 12.5%", -12.5, (0, -10, -20)),
    ("如果日销涨 15% 呢？", None, (0, 15)),
    ("对比日销涨 10% 和 25%", None, (0, 10, 25)),
    ("把日销假设改成涨 15%", None, (0, 15)),
    ("假设下降10%", None, (0, -10)),
    ("日销量提高200%", None, (0, 200)),
])
def test_scenario_binding(db, buyer, q, budget, uplifts):
    bound = _bind(db, buyer, q, task_kind="followup", last=_last(buyer))
    assert bound.kind == "what_if" and bound.domains == ("stock",)
    assert bound.budget_change_pct == budget and bound.sales_uplift_pcts == uplifts
    assert bound.warehouse_id == WEST


def test_what_if_isolation_and_new_listing_validation(db, buyer):
    q = "如果预算增加20%呢？"
    fields = dict(task_kind="hypothetical_calc")
    assert _bind(db, buyer, q, **fields).status == "fallback"
    inferred = _bind(db, buyer, "再试一下", assumptions=["日销涨10%和10%和25%"], last=_last(buyer), **fields)
    assert inferred.sales_uplift_pcts == (0, 10, 25)
    assert _bind(db, buyer, q, last=dict(_last(buyer), scope="changed"), **fields).status == "clarify"
    assert _bind(db, buyer, q, last=dict(_last(buyer), user_id="other"), **fields).status == "clarify"
    assert _bind(db, buyer, q, last=dict(_last(buyer), session_id="other"),
                 params={"session_id": "current"}, **fields).status == "clarify"
    assert _bind(db, buyer, "换英国站，" + q, last=_last(buyer), **fields).status == "clarify"
    switched = _bind(db, buyer, "换英国站，" + q, last=_last(buyer, sku_code="SKU-A300"), **fields)
    assert switched.store_id == UK and switched.warehouse_id is None
    for invalid in ("预算减少100%", "日销降90%", "日销增加201%", "预算增加120%"):
        assert _bind(db, buyer, invalid, last=_last(buyer), **fields).status == "clarify"
    for restricted in (replace(buyer, allowed_modules=()), replace(buyer, allowed_store_ids=(UK,)),
                       replace(buyer, allowed_warehouse_ids=(EAST,))):
        with pytest.raises(PermissionError):
            _bind(db, restricted, q, last=_last(restricted), **fields)


def test_what_if_refreshes_stock_keeps_precision_and_never_forecasts_profit(db, buyer, tools):
    calls, data = tools
    session = {"session_id": "stage-two-test"}
    _run(db, buyer, _bind(db, buyer), params=session)
    last = memory.get_session_history(buyer.user_id, buyer.role, session["session_id"])[-1]
    assert last["scope"] == chat_history.scope_key(buyer) and last["demo_scope"]["domain"] == "diagnostic"
    assert "available" not in last["demo_scope"]
    calls.clear()
    bound = _bind(db, buyer, "如果预算增加 20% 呢？", task_kind="followup", last=last, params=session)
    result = _run(db, buyer, bound, params=session)
    assert result.route == "diagnostic" and result.answer_status == "answered" and result.answer_mode == "decision"
    assert [name for name, _ in calls] == [STOCK]
    assert [e.value for e in result.evidence if e.source_id == "what_if_simulation"] == [3.41, 3.10, 2.84]
    assert all(text in result.summary for text in ("3.41", "3.10", "2.84", "预算上调 +20%", "不编造利润预测"))
    assert result.missing_items == ["增量订单转化弹性", "单件广告前边际贡献"]
    assert result.draft_ref is None and result.record_list
    data[STOCK]["items"][0].update(recent_daily_sales=5.29, demand_qty=37)
    assert "3.41" in _run(db, buyer, bound).summary
    data[STOCK]["items"][0].update(available=37)
    assert "7.00" in _run(db, buyer, bound).summary
    data[STOCK]["items"][0].update(recent_daily_sales=0, demand_qty=0)
    assert _run(db, buyer, bound).answer_status == "clarify"
    data[STOCK]["items"].pop(0)
    assert _run(db, buyer, bound).answer_status == "clarify"
