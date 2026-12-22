"""Stage 4 deterministic tests for IntentIR specialist extensions, specialist_hub, and v4_router.

Zero model calls, zero network calls, isolated in-memory SQLite catalog and RBAC tables.
"""

from __future__ import annotations

import ast
from dataclasses import replace
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.copilot import intent_ir, specialist_hub, v4_router
from app.ai.copilot.specialist_hub import (
    SPECIALIST_SPECS,
    BoundSpecialistRequest,
    bind_specialist_ir,
    run_specialist,
)
from app.ai.runtime.audit import tool_tracker_scope
from app.ai.runtime.budget import ExecutionBudget
from app.ai.schemas import AIScenarioResponse, DraftRef, GraphStepTrace
from app.core.security import MODULES, UserContext, employee_context
from app.domains.procurement.service import decision_day
from app.models.entities import (
    Listing,
    Platform,
    Product,
    RolePermission,
    SKU,
    Store,
    User,
    Warehouse,
)

US, UK = "store-amz-us", "store-amz-uk"
WEST, BRITAIN = "wh-fba-us", "wh-fba-uk"


def _make_admin(db: Session) -> UserContext:
    return employee_context(db.get(User, "u-admin"), db.get(RolePermission, "admin"))


def _make_specialist_response(
    scenario_key: str,
    agent_id: str,
    *,
    summary: str = "【演示数据】专员完成分析",
    draft_ref: DraftRef | None = None,
) -> AIScenarioResponse:
    return AIScenarioResponse(
        scenario=scenario_key,
        agent_id=agent_id,
        owner="test_owner",
        summary=summary,
        data_as_of="2026-12-10",
        confidence=0.88,
        model_used="deterministic-fallback",
        draft_ref=draft_ref,
        graph_trace=[GraphStepTrace(node="specialist_baseline", summary="专员基线取证")],
    )


@pytest.fixture(autouse=True)
def no_business_tools():
    with tool_tracker_scope() as tracker:
        yield
        assert tracker.total_calls == 0


@pytest.fixture
def env_db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        models = (RolePermission, User, Platform, Store, Warehouse, Product, SKU, Listing)
        SKU.metadata.create_all(engine, tables=[m.__table__ for m in models])
        with Session(engine) as db:
            db.add(
                RolePermission(
                    role="admin",
                    title="管理员",
                    home_module="dashboard",
                    allowed_modules=",".join(MODULES),
                    allowed_actions="",
                )
            )
            db.add(
                User(
                    id="u-admin",
                    username="admin",
                    display_name="管理员",
                    role="admin",
                    allowed_store_ids="*",
                    allowed_warehouse_ids="*",
                    status="active",
                )
            )
            db.add(Platform(id="amz", code="AMZ", name="Amazon"))
            for sid, site, currency, wid, wh_code in (
                (US, "US", "USD", WEST, "FBA-US-ONT8"),
                (UK, "UK", "GBP", BRITAIN, "FBA-UK-BHX4"),
            ):
                db.add(
                    Store(
                        id=sid,
                        platform_id="amz",
                        store_code=site,
                        store_name=site,
                        marketplace=site,
                        currency=currency,
                    )
                )
                db.add(
                    Warehouse(
                        id=wid,
                        code=wh_code,
                        name=wh_code,
                        warehouse_type="fba_" + site.lower(),
                    )
                )
            for code, title in (("A100", "桌面双层金属收纳架"), ("A400", "旅行收纳袋")):
                db.add(Product(id=code, code=code, name=title, category="收纳"))
                db.add(
                    SKU(
                        id=code,
                        sku_code=f"SKU-{code}",
                        product_id=code,
                        title=title,
                        currency="USD",
                        unit_cost=2,
                        sale_price=8,
                    )
                )
            # A100 listed only in US; A400 listed in both US and UK for multi-site ambiguity tests.
            db.add(Listing(id="l-a100-us", store_id=US, sku_id="A100", asin="B0A100US", msku="MSKU-A100-US", title="A100 US"))
            db.add(Listing(id="l-a400-us", store_id=US, sku_id="A400", asin="B0A400US", msku="MSKU-A400-US", title="A400 US"))
            db.add(Listing(id="l-a400-uk", store_id=UK, sku_id="A400", asin="B0A400UK", msku="MSKU-A400-UK", title="A400 UK"))
            db.commit()
            yield db
    finally:
        engine.dispose()


def test_ir_data_context_only_visible_metadata_and_authorized_sites(env_db: Session):
    admin = _make_admin(env_db)
    us = replace(admin, role="operator", allowed_store_ids=(US,), allowed_warehouse_ids=(WEST,))
    # An earlier-sorting UK exclusive, an archived SKU and a paused listing must
    # not consume any of the US user's catalog slots.
    for code, store, status, listing_status in (
        ("A001", UK, "active", "active"),
        ("A002", US, "archived", "active"),
        ("A003", US, "active", "paused"),
    ):
        env_db.add(SKU(id=code, sku_code=f"SKU-{code}", title="不可见名称", product_id="A100",
                       unit_cost=123.45, sale_price=678.90, status=status))
        env_db.add(Listing(id=f"private-{code}", store_id=store, sku_id=code, asin=code,
                           msku=code, title="不可见刊登", listing_status=listing_status))
    env_db.commit()
    context = v4_router.build_ir_data_context(env_db, us, max_skus=2)
    assert context == {
        "business_day": decision_day().isoformat(),
        "stores": [{"site": "US", "store_code": "US", "store_name": "US", "currency": "USD"}],
        "warehouses": [{"code": "FBA-US-ONT8", "name": "FBA-US-ONT8", "type": "fba_us"}],
        "skus": [
            {"sku_code": "SKU-A100", "title": "桌面双层金属收纳架", "sites": ["US"]},
            {"sku_code": "SKU-A400", "title": "旅行收纳袋", "sites": ["US"]},
        ],
        "catalog_truncated": False,
    }
    encoded = json.dumps(context, ensure_ascii=False)
    assert all(word not in encoded for word in (
        UK, BRITAIN, "UK", "GBP", "SKU-A001", "不可见", "unit_cost", "sale_price", "profit",
        "quantity", "available", "on_hand", "safety_stock", "store_id", "warehouse_id", "user_id",
    ))
    all_sites = v4_router.build_ir_data_context(env_db, admin)
    assert [item["sku_code"] for item in all_sites["skus"]] == ["SKU-A001", "SKU-A100", "SKU-A400"]
    assert set(all_sites["skus"][-1]["sites"]) == {"US", "UK"}
    assert v4_router.build_ir_data_context(env_db, replace(admin, role="operator")) == all_sites
    assert v4_router.build_ir_data_context(env_db, replace(us, allowed_store_ids=()))["skus"] == []
    no_modules = v4_router.build_ir_data_context(env_db, replace(us, allowed_modules=()))
    assert no_modules["warehouses"] == no_modules["skus"] == []


def test_ir_catalog_limits_distinct_skus_after_site_grouping(env_db: Session):
    admin = _make_admin(env_db)
    env_db.add(Listing(id="extra", store_id=UK, sku_id="A100", asin="ALT", msku="ALT", title="另一站"))
    env_db.commit()
    full = v4_router.build_ir_data_context(env_db, admin, max_skus=2)
    assert len(full["skus"]) == 2 and full["catalog_truncated"] is False
    limited = v4_router.build_ir_data_context(env_db, admin, max_skus=1)
    assert limited["catalog_truncated"] is True
    assert limited["skus"] == [{"sku_code": "SKU-A100", "title": "桌面双层金属收纳架", "sites": ["US", "UK"]}]
    empty = v4_router.build_ir_data_context(env_db, admin, max_skus=0)
    assert empty["skus"] == [] and empty["catalog_truncated"] is True


def test_ir_catalog_default_limit_and_no_autoflush(env_db: Session):
    admin = _make_admin(env_db)
    for number in reversed(range(39)):
        code = f"B{number:03d}"
        env_db.add(SKU(id=code, sku_code=f"SKU-{code}", title=code, product_id="A100",
                       unit_cost=99, sale_price=199))
        env_db.add(Listing(id=code, store_id=US, sku_id=code, asin=code, msku=code, title=code))
    env_db.commit()
    pending = env_db.get(SKU, "A100")
    pending.title = "未提交的名字"
    result = v4_router.build_ir_data_context(env_db, admin)
    assert result["catalog_truncated"] is True and len(result["skus"]) == 40
    assert result["skus"][0]["title"] == "桌面双层金属收纳架"
    assert result["skus"][-1]["sku_code"] == "SKU-B037"
    assert pending in env_db.dirty


# ---------------------------------------------------------------------------
# 1. IntentIR accepts supplier / listing and up to 5 domains
# ---------------------------------------------------------------------------


def test_intent_ir_accepts_supplier_listing_and_five_domains():
    raw_single = json.dumps(
        {"task_kind": "diagnostic", "domains": ["supplier"], "confidence": 0.9},
        ensure_ascii=False,
    )
    ir_sup = intent_ir.validate_intent_ir_json(raw_single)
    assert ir_sup.domains == ["supplier"]

    ir_listing = intent_ir.validate_intent_ir_json(
        json.dumps(
            {"task_kind": "diagnostic", "domains": ["listing"], "sku_codes": ["a100"], "confidence": 0.92},
            ensure_ascii=False,
        )
    )
    assert ir_listing.domains == ["listing"]
    assert ir_listing.sku_codes == ["SKU-A100"]

    ir_five = intent_ir.validate_intent_ir_json(
        json.dumps(
            {
                "task_kind": "diagnostic",
                "domains": ["profit", "ads", "stock", "restock", "returns"],
                "sku_codes": ["SKU-A100"],
                "needs_decision_review": True,
            },
            ensure_ascii=False,
        )
    )
    assert ir_five.domains == ["profit", "ads", "stock", "restock", "returns"]

    with pytest.raises((ValidationError, ValueError)):
        intent_ir.validate_intent_ir_json(
            json.dumps(
                {
                    "task_kind": "diagnostic",
                    "domains": ["profit", "ads", "stock", "restock", "returns", "supplier"],
                },
                ensure_ascii=False,
            )
        )

    assert '"supplier"' in intent_ir.SYSTEM_PROMPT
    assert '"listing"' in intent_ir.SYSTEM_PROMPT
    assert "最多 5 项" in intent_ir.SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# 2. Binding Agent 02 / 03 / 07 / 09 (and deep-intent domains 04 / 05 / 06 / 08)
# ---------------------------------------------------------------------------


def test_bind_specialist_ir_supplier_listing_logistics_and_returns(env_db: Session):
    admin = _make_admin(env_db)

    # Agent 02: no SKU required, passes warehouse_id and period_days
    ir_sup = intent_ir.IntentIR(task_kind="diagnostic", domains=["supplier"], sales_window_days=14)
    b_sup = bind_specialist_ir(
        env_db,
        admin,
        ir_sup,
        question="帮我评估供应商履约表现",
        params={"warehouse_id": WEST, "period_days": 90},
    )
    assert b_sup.status == "ready"
    assert (b_sup.agent_id, b_sup.scenario_key) == ("Agent 02", "supplier_evaluation")
    assert b_sup.params["warehouse_id"] == WEST
    assert b_sup.params["sales_window_days"] == 14
    assert b_sup.params["period_days"] == 90
    assert "sku_code" not in b_sup.params

    # Agent 03: SKU with unique listing auto-resolves catalog store
    ir_list_ok = intent_ir.IntentIR(task_kind="diagnostic", domains=["listing"], sku_codes=["A100"])
    b_list = bind_specialist_ir(env_db, admin, ir_list_ok, question="给 A100 生成 Listing 优化建议", params={})
    assert b_list.status == "ready"
    assert (b_list.agent_id, b_list.scenario_key) == ("Agent 03", "listing_optimization")
    assert b_list.params["sku_code"] == "SKU-A100"
    assert b_list.params["store_id"] == US
    assert b_list.sources["store_id"] == "catalog"

    # Agent 03: missing SKU clarifies
    ir_list_missing = intent_ir.IntentIR(task_kind="diagnostic", domains=["listing"])
    b_list_miss = bind_specialist_ir(env_db, admin, ir_list_missing, question="生成 Listing 优化建议", params={})
    assert b_list_miss.status == "clarify" and "SKU" in b_list_miss.clarify_message

    # Agent 03: multi-site SKU without store clarifies
    ir_list_multi = intent_ir.IntentIR(task_kind="diagnostic", domains=["listing"], sku_codes=["A400"])
    b_list_multi = bind_specialist_ir(env_db, admin, ir_list_multi, question="给 A400 做 Listing 优化", params={})
    assert b_list_multi.status == "clarify" and "站点" in b_list_multi.clarify_message

    # Agent 07: requires logistics module and truncates question to 240 chars
    long_q = "排查 A100 在途货件 ETA 延误风险" + "详情" * 160
    ir_log = intent_ir.IntentIR(task_kind="diagnostic", domains=["logistics"], sku_codes=["A100"], sales_window_days=7)
    b_log = bind_specialist_ir(env_db, admin, ir_log, question=long_q, params={"warehouse_id": WEST})
    assert b_log.status == "ready"
    assert (b_log.agent_id, b_log.scenario_key) == ("Agent 07", "logistics_eta_risk")
    assert len(b_log.params["question"]) == 240
    assert SPECIALIST_SPECS["logistics"].required_modules == ("logistics",)

    # Agent 09: maps sales_window_days -> days and omits question / warehouse_id
    ir_rma = intent_ir.IntentIR(task_kind="diagnostic", domains=["returns"], sku_codes=["A100"], sales_window_days=30)
    b_rma = bind_specialist_ir(env_db, admin, ir_rma, question="做一份 A100 退货与售后洞察", params={"store_id": US})
    assert b_rma.status == "ready"
    assert (b_rma.agent_id, b_rma.scenario_key) == ("Agent 09", "return_insights")
    assert b_rma.params == {"sku_code": "SKU-A100", "store_id": US, "days": 30}
    assert "question" not in b_rma.params
    assert "sales_window_days" not in b_rma.params


def test_bind_specialist_ir_deep_intent_domains_and_pm_workbench(env_db: Session):
    admin = _make_admin(env_db)
    for domain, expected_agent, q in (
        ("sales", "Agent 04", "深度诊断 A100 销售异常原因"),
        ("ads", "Agent 05", "深度诊断 A100 广告投放风险"),
        ("stock", "Agent 06", "诊断 A100 库存健康状态"),
        ("profit", "Agent 08", "对 A100 做利润归因分析"),
    ):
        ir = intent_ir.IntentIR(task_kind="diagnostic", domains=[domain], sku_codes=["A100"], sales_window_days=7)
        bound = bind_specialist_ir(env_db, admin, ir, question=q, params={"store_id": US})
        assert bound.status == "ready", (domain, bound)
        assert bound.agent_id == expected_agent

    pm = UserContext(
        user_id="u-pm",
        username="pm",
        display_name="PM",
        role="pm",
        allowed_store_ids=(US,),
        allowed_warehouse_ids=(WEST,),
        allowed_modules=("ai_workbench",),
    )
    ir_profit = intent_ir.IntentIR(task_kind="diagnostic", domains=["profit"], sku_codes=["A100"])
    b_pm = bind_specialist_ir(env_db, pm, ir_profit, question="深度归因分析 A100 利润下滑", params={"store_id": US})
    assert b_pm.status == "ready" and b_pm.agent_id == "Agent 08"


@pytest.mark.parametrize("question,domain,agent", [
    ("追查利润去了哪里", "profit", "Agent 08"),
    ("钱被谁吃掉了", "profit", "Agent 08"),
    ("怎么越卖越亏", "profit", "Agent 08"),
    ("哪块在拖后腿", "profit", "Agent 08"),
    ("单子都去哪了", "sales", "Agent 04"),
    ("这钱烧得值不值", "ads", "Agent 05"),
    ("货压在仓里出不去", "stock", "Agent 06"),
    ("销量腰斩，现在的库存还能卖几天？", "stock", "Agent 06"),
])
def test_colloquial_single_domain_diagnosis_trusts_ir(env_db: Session, question, domain, agent):
    ir = intent_ir.IntentIR(task_kind="diagnostic", domains=[domain])
    bound = bind_specialist_ir(env_db, _make_admin(env_db), ir, question=question, params={})
    assert (bound.status, bound.agent_id) == ("ready", agent)
    assert "sku_code" not in bound.params


# ---------------------------------------------------------------------------
# 3. Multi-domain / fact_query / SQL / GUIDANCE all fall back cleanly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question,kwargs",
    [
        ("A100 利润和广告怎么联动优化", dict(task_kind="diagnostic", domains=["profit", "ads"])),
        ("A100 近7天广告ACOS是多少", dict(task_kind="fact_query", domains=["ads"])),
        ("A100 近7天广告ACOS是多少", dict(task_kind="diagnostic", domains=["ads"])),
        ("查下A100美西仓可用库存", dict(task_kind="diagnostic", domains=["stock"])),
        ("A100 美西仓还能卖几天", dict(task_kind="diagnostic", domains=["stock"], sku_codes=["A100"])),
        ("A100 还能卖几天？", dict(task_kind="diagnostic", domains=["stock"], stock_metric="coverage_days")),
        ("A100 近7天销量多少", dict(task_kind="diagnostic", domains=["sales"])),
        ("请帮我查一下美国站 SKU-A100 近14天的贡献利润是多少？", dict(task_kind="diagnostic", domains=["profit"])),
        ("按 SKU 分组评估销售异常", dict(task_kind="diagnostic", domains=["sales"], group_by=["sku"])),
        ("诊断前 3 名销售异常商品", dict(task_kind="diagnostic", domains=["sales"], top_n=3)),
        (
            "诊断可用库存低于 20 的商品",
            dict(
                task_kind="diagnostic",
                domains=["stock"],
                filters=[intent_ir.FilterSpec(field="available", op="<", value=20)],
            ),
        ),
        ("如果覆盖不足 7 天就排查物流风险", dict(task_kind="diagnostic", domains=["logistics"], has_condition=True)),
        ("假设销量翻倍后诊断库存健康", dict(task_kind="diagnostic", domains=["stock"], assumptions=["销量翻倍"])),
        ("排查 A100 和 A400 的退货洞察", dict(task_kind="diagnostic", domains=["returns"], sku_codes=["A100", "A400"])),
        ("按 SOP 流程怎么评估供应商履约", dict(task_kind="diagnostic", domains=["supplier"])),
        ("诊断 A100 销售异常", dict(task_kind="diagnostic", domains=["sales"], params={"query_mode": "nl2sql"})),
    ],
)
def test_non_specialist_requests_fallback_without_touching_db(question: str, kwargs: dict[str, Any]):
    params = kwargs.pop("params", {})
    ir = intent_ir.IntentIR(**kwargs)
    bound = bind_specialist_ir(None, None, ir, question=question, params=params)  # type: ignore[arg-type]
    assert bound == BoundSpecialistRequest(status="fallback")


# ---------------------------------------------------------------------------
# 4. Strict 403 RBAC permission guards
# ---------------------------------------------------------------------------


def test_rbac_denials_always_raise_permission_error(env_db: Session):
    # Missing module access (logistics for Agent 07)
    no_logistics = UserContext(
        user_id="u-wh",
        username="wh",
        display_name="仓管",
        role="ops",
        allowed_store_ids=(US,),
        allowed_warehouse_ids=(WEST,),
        allowed_modules=("inventory",),
    )
    with pytest.raises(PermissionError):
        bind_specialist_ir(
            env_db,
            no_logistics,
            intent_ir.IntentIR(task_kind="diagnostic", domains=["logistics"]),
            question="排查 A100 在途货件 ETA 延误风险",
            params={},
        )

    # Missing cost permission (Agent 08 with warehouse role)
    no_cost = UserContext(
        user_id="u-wh2",
        username="wh2",
        display_name="仓库",
        role="warehouse",
        allowed_store_ids=(US,),
        allowed_warehouse_ids=(WEST,),
        allowed_modules=("finance", "ads", "inventory"),
    )
    with pytest.raises(PermissionError):
        bind_specialist_ir(
            env_db,
            no_cost,
            intent_ir.IntentIR(task_kind="diagnostic", domains=["profit"], sku_codes=["A100"]),
            question="深度归因分析 A100 利润下滑",
            params={"store_id": US},
        )

    # Missing money permission (Agent 05 with warehouse role)
    with pytest.raises(PermissionError):
        bind_specialist_ir(
            env_db,
            no_cost,
            intent_ir.IntentIR(task_kind="diagnostic", domains=["ads"], sku_codes=["A100"]),
            question="深度诊断 A100 广告投放异常",
            params={"store_id": US},
        )

    # Missing inventory cross-module requirement on Agent 05 via require_scenario
    ads_only = UserContext(
        user_id="u-ads",
        username="ads",
        display_name="广告专员",
        role="ops",
        allowed_store_ids=(US,),
        allowed_warehouse_ids=(WEST,),
        allowed_modules=("ads",),
    )
    with pytest.raises(PermissionError):
        bind_specialist_ir(
            env_db,
            ads_only,
            intent_ir.IntentIR(task_kind="diagnostic", domains=["ads"], sku_codes=["A100"]),
            question="深度诊断 A100 广告投放异常",
            params={"store_id": US},
        )

    # Disallowed role for Agent 02 even when procurement module is granted
    ops_proc = UserContext(
        user_id="u-ops",
        username="ops",
        display_name="运营",
        role="ops",
        allowed_store_ids=(US,),
        allowed_warehouse_ids=(WEST,),
        allowed_modules=("procurement",),
    )
    with pytest.raises(PermissionError):
        bind_specialist_ir(
            env_db,
            ops_proc,
            intent_ir.IntentIR(task_kind="diagnostic", domains=["supplier"]),
            question="帮我评估供应商履约表现",
            params={},
        )

    # Unauthorized store / warehouse
    us_only = UserContext(
        user_id="u-us",
        username="us",
        display_name="美站运营",
        role="ops",
        allowed_store_ids=(US,),
        allowed_warehouse_ids=(WEST,),
        allowed_modules=("rma", "inventory", "logistics"),
    )
    with pytest.raises(PermissionError):
        bind_specialist_ir(
            env_db,
            us_only,
            intent_ir.IntentIR(task_kind="diagnostic", domains=["returns"], sku_codes=["A400"]),
            question="做一份英国站 A400 退货洞察",
            params={"store_id": UK},
        )
    with pytest.raises(PermissionError):
        bind_specialist_ir(
            env_db,
            us_only,
            intent_ir.IntentIR(task_kind="diagnostic", domains=["logistics"], sku_codes=["A100"]),
            question="排查 A100 在途货件 ETA 延误风险",
            params={"warehouse_id": BRITAIN},
        )


# ---------------------------------------------------------------------------
# 5. Read-only safety invariants & budget guards
# ---------------------------------------------------------------------------


def test_readonly_invariants_write_rejection_dirty_session_draft_ref_and_budget(env_db: Session):
    admin = _make_admin(env_db)

    # Write request rejected at bind stage
    refused = bind_specialist_ir(
        env_db,
        admin,
        intent_ir.IntentIR(task_kind="diagnostic", domains=["ads"], is_write_request=True),
        question="帮我把 A100 广告预算调高并创建草稿",
        params={"mode": "create_draft"},
    )
    assert refused.status == "clarify" and "只读" in refused.clarify_message

    # Write params are stripped from allowlisted specialist_params
    bound = bind_specialist_ir(
        env_db,
        admin,
        intent_ir.IntentIR(task_kind="diagnostic", domains=["supplier"]),
        question="帮我评估供应商履约表现",
        params={"mode": "create_draft", "create_draft": True, "action": "delete", "user_id": "spoof"},
    )
    assert bound.status == "ready"
    for key in ("mode", "create_draft", "action", "user_id"):
        assert key not in bound.params

    # Budget exhaustion (time & reads) returns partial with 0 calls
    calls = 0

    def _count_invoker(scenario_key, *, db, user, params):
        nonlocal calls
        calls += 1
        return _make_specialist_response(scenario_key, "Agent 02")

    time_budget = ExecutionBudget(seconds=0.0, max_reads=4)
    t_resp = run_specialist(env_db, admin, bound, budget=time_budget, invoker=_count_invoker)
    assert t_resp.answer_status == "partial" and "时间预算" in t_resp.summary and calls == 0

    read_budget = ExecutionBudget(seconds=10.0, max_reads=1)
    read_budget.consume_read()
    r_resp = run_specialist(env_db, admin, bound, budget=read_budget, invoker=_count_invoker)
    assert r_resp.answer_status == "partial" and "上限" in r_resp.summary and calls == 0

    # Dirty DB session triggers rollback and hard block
    def _dirty_invoker(scenario_key, *, db, user, params):
        db.add(Product(id="evil", code="EVIL", name="非法写入", category="bad"))
        return _make_specialist_response(scenario_key, "Agent 02")

    with pytest.raises(RuntimeError, match="安全阻断"):
        run_specialist(env_db, admin, bound, budget=ExecutionBudget(seconds=10.0, max_reads=3), invoker=_dirty_invoker)
    assert not env_db.new and not env_db.dirty and not env_db.deleted
    assert env_db.get(Product, "evil") is None

    # Unexpected non-empty draft_ref is cleared and flagged
    def _draft_invoker(scenario_key, *, db, user, params):
        return _make_specialist_response(
            scenario_key,
            "Agent 02",
            draft_ref=DraftRef(
                draft_id="d-1",
                action_type="create_po",
                status="draft",
                title="非法草稿",
                request_key="rk-1",
            ),
        )

    draft_resp = run_specialist(
        env_db,
        admin,
        bound,
        budget=ExecutionBudget(seconds=10.0, max_reads=3),
        invoker=_draft_invoker,
    )
    assert draft_resp.draft_ref is None
    assert draft_resp.answer_status == "partial"
    assert any(step.node == "readonly_guard" for step in draft_resp.graph_trace)
    assert any("安全告警" in item for item in draft_resp.limitations)


# ---------------------------------------------------------------------------
# 6. End-to-end v4_router.apply_v4_ir routing and trace chain
# ---------------------------------------------------------------------------


def test_v4_router_apply_v4_ir_dispatches_specialist_and_preserves_trace(env_db: Session):
    admin = _make_admin(env_db)
    ir = intent_ir.IntentIR(task_kind="diagnostic", domains=["supplier"], sales_window_days=14)
    seen: list[tuple[str, dict[str, Any]]] = []

    def _runner(db, user, bound: BoundSpecialistRequest, *, budget: ExecutionBudget):
        seen.append((bound.scenario_key or "", dict(bound.params)))
        return run_specialist(
            db,
            user,
            bound,
            budget=budget,
            invoker=lambda sk, *, db, user, params: _make_specialist_response(sk, bound.agent_id or ""),
        )

    def _forbid_execute(*args, **kwargs):
        raise AssertionError("不得走切片 1/3 通用 execute")

    resp = v4_router.apply_v4_ir(
        env_db,
        admin,
        {"warehouse_id": WEST},
        "帮我评估供应商履约表现",
        ir,
        turns=[],
        execute=_forbid_execute,
        budget=ExecutionBudget(seconds=10.0, max_reads=3),
        specialist_runner=_runner,
    )
    assert resp is not None
    assert resp.route == "specialist"
    assert resp.agent_id == "Agent 10"
    assert resp.scenario == "global_copilot"
    assert [step.node for step in resp.graph_trace[:3]] == [
        "v4_intent_ir",
        "specialist:Agent 02",
        "specialist_baseline",
    ]
    assert seen and seen[0][0] == "supplier_evaluation"

    # Multi-domain diagnostic IR must NOT be hijacked by specialist_runner
    diag_seen: list[str] = []

    def _diag_runner(db, user, bound, *, params, budget):
        diag_seen.append(bound.kind or "")
        return AIScenarioResponse(
            scenario="global_copilot",
            agent_id="Agent 10",
            owner="core",
            route="diagnostic",
            summary="【演示数据】多域综合诊断",
            data_as_of="2026-12-10",
            graph_trace=[],
        )

    multi_ir = intent_ir.IntentIR(task_kind="diagnostic", domains=["profit", "ads"], sku_codes=["A100"])
    multi_resp = v4_router.apply_v4_ir(
        env_db,
        admin,
        {"store_id": US},
        "A100 利润和广告联动诊断",
        multi_ir,
        turns=[],
        execute=_forbid_execute,
        budget=ExecutionBudget(seconds=10.0, max_reads=3),
        diagnostic_runner=_diag_runner,
        specialist_runner=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("多域诊断不得进入专员单域调度")),
    )
    assert multi_resp is not None and multi_resp.route == "diagnostic"
    assert diag_seen == ["comprehensive"]


# ---------------------------------------------------------------------------
# 7. Post-invocation verify_user_scope & acyclic import guard
# ---------------------------------------------------------------------------


def test_post_invocation_scope_recheck_and_acyclic_imports(env_db: Session):
    admin = _make_admin(env_db)
    bound = bind_specialist_ir(
        env_db,
        admin,
        intent_ir.IntentIR(task_kind="diagnostic", domains=["supplier"]),
        question="帮我评估供应商履约表现",
        params={},
    )
    assert bound.status == "ready"

    # Revoke user status in a separate session during specialist execution
    def _revoking_invoker(scenario_key, *, db, user, params):
        with Session(db.get_bind()) as other:
            db_user = other.get(User, "u-admin")
            assert db_user is not None
            db_user.status = "inactive"
            other.commit()
        return _make_specialist_response(scenario_key, "Agent 02")

    with pytest.raises(PermissionError):
        run_specialist(
            env_db,
            admin,
            bound,
            budget=ExecutionBudget(seconds=10.0, max_reads=3),
            invoker=_revoking_invoker,
        )

    # Static AST check: specialist_hub.py never imports orchestrator or v4_router
    hub_path = Path(specialist_hub.__file__).resolve()
    tree = ast.parse(hub_path.read_text(encoding="utf-8"), filename=str(hub_path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            imported.add(mod)
            for alias in node.names:
                imported.add(f"{mod}.{alias.name}" if mod else alias.name)
    for forbidden in ("orchestrator", "v4_router"):
        assert not any(forbidden in item.split(".") for item in imported), imported
