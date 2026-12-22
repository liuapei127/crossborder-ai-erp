"""Controlled read-only specialist delegation hub for Agent 10 (V4 Stage 4).

Dispatches single-domain deep diagnostic/evaluation/optimization IntentIR requests
to registered specialist agents (Agent 02-09) under strict RBAC, scope validation,
execution budget enforcement, and hard read-only guards.

Strictly acyclic: never imports orchestrator.py or v4_router.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Callable, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.registry import agent_registry
from app.ai.runtime.budget import ExecutionBudget
from app.ai.runtime.runner import verify_user_scope
from app.ai.schemas import AIScenarioResponse, GraphStepTrace
from app.core.security import UserContext, scheduled_user
from app.domains.catalog.service import CatalogScope
from app.models.entities import Listing, SKU

from .intent_ir import IntentIR
from .ir_sql_binder import _scope
from .planning import GUIDANCE, sku_codes


@dataclass(frozen=True)
class SpecialistSpec:
    domain: str
    scenario_key: str
    agent_id: str
    name: str
    required_modules: tuple[str, ...]
    requires_money: bool = False
    requires_cost: bool = False
    requires_sku: bool = False
    requires_warehouse: bool = False
    allowed_roles: tuple[str, ...] = ()
    accepts_warehouse: bool = False
    accepts_question: bool = True
    question_max_len: int | None = None
    window_param: str | None = "sales_window_days"
    allowed_windows: frozenset[int] | None = None
    window_range: tuple[int, int] | None = None
    allow_pm_workbench: bool = False


# Permission mappings are aligned with app/core/security.py and each specialist's
# own contracts:
# - Agent 02 (supplier_evaluation): procurement + roles(admin,buyer,approver) + money + cost + >=1 warehouse
# - Agent 03 (listing_optimization): catalog + unique SKU & store
# - Agent 04 (sales_anomaly): sales (no warehouse dimension)
# - Agent 05 (ad_diagnosis): ads (+ inventory via require_scenario unless cross_domain) + money
# - Agent 06 (inventory_health): inventory + >=1 warehouse
# - Agent 07 (logistics_eta_risk): logistics + >=1 warehouse (see eta_investigation/contracts.py)
# - Agent 08 (profit_attribution): finance (compatible with pm + ai_workbench) + money + cost
# - Agent 09 (return_insights): rma (feedback.Scope accepts days, rejects question/warehouse_id)
SPECIALIST_SPECS: dict[str, SpecialistSpec] = {
    "supplier": SpecialistSpec(
        domain="supplier",
        scenario_key="supplier_evaluation",
        agent_id="Agent 02",
        name="供应商评估",
        required_modules=("procurement",),
        requires_money=True,
        requires_cost=True,
        requires_sku=False,
        requires_warehouse=True,
        allowed_roles=("admin", "buyer", "approver"),
        accepts_warehouse=True,
        accepts_question=True,
        question_max_len=400,
        window_param="sales_window_days",
        allowed_windows=frozenset({7, 14, 30}),
    ),
    "listing": SpecialistSpec(
        domain="listing",
        scenario_key="listing_optimization",
        agent_id="Agent 03",
        name="Listing 优化",
        required_modules=("catalog",),
        requires_money=False,
        requires_cost=False,
        requires_sku=True,
        accepts_warehouse=False,
        accepts_question=True,
        window_param=None,
    ),
    "sales": SpecialistSpec(
        domain="sales",
        scenario_key="sales_anomaly",
        agent_id="Agent 04",
        name="销售异常诊断",
        required_modules=("sales",),
        requires_sku=False,
        accepts_warehouse=False,
        accepts_question=True,
        window_param="sales_window_days",
        window_range=(1, 30),
    ),
    "ads": SpecialistSpec(
        domain="ads",
        scenario_key="ad_diagnosis",
        agent_id="Agent 05",
        name="广告投放诊断",
        required_modules=("ads",),
        requires_money=True,
        requires_sku=False,
        accepts_warehouse=False,
        accepts_question=True,
        question_max_len=600,
        window_param="sales_window_days",
        window_range=(1, 30),
    ),
    "stock": SpecialistSpec(
        domain="stock",
        scenario_key="inventory_health",
        agent_id="Agent 06",
        name="库存健康与风险",
        required_modules=("inventory",),
        requires_sku=False,
        requires_warehouse=True,
        accepts_warehouse=True,
        accepts_question=False,
        window_param="sales_window_days",
        allowed_windows=frozenset({7, 14, 30}),
    ),
    "logistics": SpecialistSpec(
        domain="logistics",
        scenario_key="logistics_eta_risk",
        agent_id="Agent 07",
        name="物流 ETA 与履约风险",
        required_modules=("logistics",),
        requires_sku=False,
        requires_warehouse=True,
        accepts_warehouse=True,
        accepts_question=True,
        question_max_len=240,
        window_param="sales_window_days",
        allowed_windows=frozenset({7, 14, 30}),
    ),
    "profit": SpecialistSpec(
        domain="profit",
        scenario_key="profit_attribution",
        agent_id="Agent 08",
        name="利润分析与归因",
        required_modules=("finance",),
        requires_money=True,
        requires_cost=True,
        requires_sku=False,
        accepts_warehouse=False,
        accepts_question=True,
        window_param="sales_window_days",
        window_range=(1, 30),
        allow_pm_workbench=True,
    ),
    "returns": SpecialistSpec(
        domain="returns",
        scenario_key="return_insights",
        agent_id="Agent 09",
        name="售后与退货洞察",
        required_modules=("rma",),
        requires_sku=False,
        accepts_warehouse=False,
        accepts_question=False,
        window_param="days",
        window_range=(1, 90),
    ),
}

_DIRECT_DIAGNOSTIC_DOMAINS = frozenset({"supplier", "listing", "logistics", "returns"})
_DEEP_INTENT_DOMAINS = frozenset({"sales", "ads", "stock", "profit"})
_DEEP_DIAGNOSTIC_RE = re.compile(
    r"深度|全面|诊断|评估|归因|异常|健康|风险|洞察|优化|排查|巡检|分析|"
    r"为什么|为何|原因|下滑|下跌|掉了|暴跌|飙升|延误|差评|客诉|浪费|建议|怎么改善",
    re.I,
)
_STRONG_DIAGNOSTIC_RE = re.compile(
    r"诊断|评估|归因|异常|健康|优化|排查|巡检|洞察|深度|分析|风险",
    re.I,
)
_SIMPLE_FACT_RE = re.compile(
    r"^(?:查|看|查询|查看|查下|帮我查|给我查|告诉我|请问)?[^，。；？?]{0,24}"
    r"(?:是多少|有多少|还有多少|够卖几天|能卖几天|几件|多少元|多少钱)[？?。]?$",
    re.I,
)
_FORBIDDEN_WRITE_KEYS = frozenset(
    {"mode", "create_draft", "action", "adoption", "strategy", "extra",
     "user", "user_id", "role", "allowed_store_ids", "allowed_warehouse_ids"}
)


@dataclass(frozen=True)
class BoundSpecialistRequest:
    status: Literal["ready", "clarify", "fallback"]
    scenario_key: str | None = None
    agent_id: str | None = None
    specialist_name: str | None = None
    domain: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    clarify_message: str = ""
    sources: dict[str, str] = field(default_factory=dict)


def _authorize_specialist(user: UserContext, spec: SpecialistSpec) -> None:
    if spec.allowed_roles:
        user.require_roles(spec.allowed_roles)

    pm_workbench_ok = (
        spec.allow_pm_workbench
        and user.role == "pm"
        and user.can_access_module("ai_workbench")
    )
    if not pm_workbench_ok:
        user.require_scenario(spec.scenario_key)
        for module in spec.required_modules:
            user.require_module_access(module)

    if spec.requires_money and not user.can_view_money:
        raise PermissionError(f"当前岗位无金额查看权，禁止调度 {spec.agent_id}（{spec.name}）。")
    if spec.requires_cost and not user.can_view_cost:
        raise PermissionError(f"当前岗位无成本查看权，禁止调度 {spec.agent_id}（{spec.name}）。")
    if spec.requires_warehouse and user.role != "admin" and not user.allowed_warehouse_ids:
        raise PermissionError(f"当前账号没有授权仓库，无法调度 {spec.agent_id}（{spec.name}）。")
    if user.role != "admin" and not user.allowed_store_ids:
        raise PermissionError(f"当前账号没有授权店铺，无法调度 {spec.agent_id}（{spec.name}）。")


def _resolve_unique_store_for_sku(db: Session, user: UserContext, sku_code: str) -> str:
    catalog = CatalogScope(db, user)
    store_ids = db.scalars(
        select(Listing.store_id)
        .join(SKU, SKU.id == Listing.sku_id)
        .where(SKU.sku_code == sku_code, Listing.store_id.in_(catalog.stores))
        .distinct()
        .limit(2)
    ).all()
    if not store_ids:
        raise ValueError("当前授权店铺没有该商品的刊登记录，请核对商品和站点。")
    if len(store_ids) > 1:
        raise ValueError("该商品在多个授权站点有刊登，请指定目标站点（如美国站或英国站）后再生成优化建议。")
    return store_ids[0]


def _resolve_window(
    spec: SpecialistSpec,
    ir: IntentIR,
    params: dict[str, Any],
    sources: dict[str, str],
) -> int | None:
    if spec.window_param is None:
        return None
    raw_page = params.get("sales_window_days")
    if raw_page is None and spec.window_param == "days":
        raw_page = params.get("days")
    if raw_page is not None and (isinstance(raw_page, bool) or not isinstance(raw_page, int)):
        raise ValueError("请用整数指定统计天数。")
    ir_window = ir.sales_window_days
    if raw_page is not None and ir_window is not None and raw_page != ir_window:
        raise ValueError("请指定一个一致的统计周期，并核对页面选择。")
    if raw_page is not None:
        window = raw_page
        sources[spec.window_param] = "page"
    elif ir_window is not None:
        window = ir_window
        sources[spec.window_param] = "ir"
    else:
        return None

    if spec.allowed_windows is not None and window not in spec.allowed_windows:
        allowed = "、".join(str(d) for d in sorted(spec.allowed_windows))
        raise ValueError(f"{spec.name}仅支持 {allowed} 天统计窗口，暂不支持 {window} 天。")
    if spec.window_range is not None:
        low, high = spec.window_range
        if not (low <= window <= high):
            raise ValueError(f"{spec.name}仅支持 {low} 至 {high} 天统计窗口，暂不支持 {window} 天。")
    return window


def _build_specialist_params(
    spec: SpecialistSpec,
    *,
    question: str,
    entities: dict[str, str | None],
    window: int | None,
    raw_params: dict[str, Any],
) -> dict[str, Any]:
    """Construct a strict read-only allowlisted parameter dict, stripping all write fields."""
    clean: dict[str, Any] = {}
    if spec.accepts_question and question.strip():
        text = question.strip()
        if spec.question_max_len is not None:
            text = text[: spec.question_max_len]
        clean["question"] = text
    if entities.get("sku_code"):
        clean["sku_code"] = entities["sku_code"]
    if entities.get("store_id"):
        clean["store_id"] = entities["store_id"]
    if spec.accepts_warehouse and entities.get("warehouse_id"):
        clean["warehouse_id"] = entities["warehouse_id"]
    if spec.window_param and window is not None:
        clean[spec.window_param] = window
    if spec.domain == "supplier":
        period_days = raw_params.get("period_days")
        if period_days is not None:
            if isinstance(period_days, bool) or not isinstance(period_days, int) or not (7 <= period_days <= 730):
                raise ValueError("供应商履约评估周期 period_days 须为 7 至 730 的整数。")
            clean["period_days"] = period_days
    for forbidden in _FORBIDDEN_WRITE_KEYS:
        clean.pop(forbidden, None)
    return clean


def bind_specialist_ir(
    db: Session,
    user: UserContext,
    ir: IntentIR,
    *,
    question: str,
    params: dict[str, Any],
) -> BoundSpecialistRequest:
    """Bind a single-domain diagnostic IntentIR to a read-only specialist request.

    Permission denials always propagate as PermissionError (403) without fallback.
    """
    if ir.is_write_request:
        return BoundSpecialistRequest(
            status="clarify",
            clarify_message="此入口仅支持只读专员分析，未执行写入、修改或创建草稿。",
        )

    if (
        ir.task_kind != "diagnostic"
        or len(ir.domains) != 1
        or ir.domains[0] not in SPECIALIST_SPECS
    ):
        return BoundSpecialistRequest(status="fallback")

    if (
        len(ir.sku_codes) > 1
        or len(ir.product_names) > 1
        or len(sku_codes(question)) > 1
        or ir.group_by
        or ir.top_n is not None
        or ir.sort_dir is not None
        or ir.agg is not None
        or ir.singular_extreme
        or ir.filters
        or ir.has_condition
        or ir.condition_threshold_days is not None
        or params.get("query_mode")
        or ir.assumptions
    ):
        return BoundSpecialistRequest(status="fallback")

    # Preserve guidance / handbook multi-source Q&A on its existing path.
    if GUIDANCE.search(question):
        return BoundSpecialistRequest(status="fallback")

    domain = ir.domains[0]
    if domain in _DEEP_INTENT_DOMAINS:
        stripped = (question or "").strip()
        if not _DEEP_DIAGNOSTIC_RE.search(stripped):
            return BoundSpecialistRequest(status="fallback")
        if _SIMPLE_FACT_RE.match(stripped) and not _STRONG_DIAGNOSTIC_RE.search(stripped):
            return BoundSpecialistRequest(status="fallback")
    elif domain not in _DIRECT_DIAGNOSTIC_DOMAINS:
        return BoundSpecialistRequest(status="fallback")

    spec = SPECIALIST_SPECS[domain]
    if ir.ambiguities:
        return BoundSpecialistRequest(
            status="clarify",
            clarify_message=f"请明确要调度 {spec.name} 的具体对象与分析范围。",
        )

    # Strict pre-authorization: never swallow PermissionError.
    _authorize_specialist(user, spec)

    sources: dict[str, str] = {}
    try:
        entities = _scope(db, user, ir, params, question, sources)
        if entities.get("warehouse_id") and not spec.accepts_warehouse:
            return BoundSpecialistRequest(
                status="clarify",
                clarify_message=f"{spec.name}不支持按仓库筛选，请改按店铺查询。",
            )
        if spec.requires_sku:
            if not entities.get("sku_code"):
                return BoundSpecialistRequest(
                    status="clarify",
                    clarify_message=f"请指定要执行{spec.name}的内部 SKU（例如 SKU-A100）和目标站点。",
                )
            if not entities.get("store_id"):
                entities["store_id"] = _resolve_unique_store_for_sku(db, user, entities["sku_code"])
                sources["store_id"] = "catalog"
        window = _resolve_window(spec, ir, params, sources)
        specialist_params = _build_specialist_params(
            spec,
            question=question,
            entities=entities,
            window=window,
            raw_params=params,
        )
    except ValueError as exc:
        return BoundSpecialistRequest(status="clarify", clarify_message=str(exc))

    return BoundSpecialistRequest(
        status="ready",
        scenario_key=spec.scenario_key,
        agent_id=spec.agent_id,
        specialist_name=spec.name,
        domain=spec.domain,
        params=specialist_params,
        sources=sources,
    )


def _default_invoke(
    scenario_key: str,
    *,
    db: Session,
    user: UserContext,
    params: dict[str, Any],
) -> AIScenarioResponse:
    agent = agent_registry.get(scenario_key)
    if agent.handler is None:
        raise RuntimeError(f"专员场景未绑定处理器: {scenario_key}")
    return agent.handler(db=db, user=user, params=params)


def _budget_partial_reply(bound: BoundSpecialistRequest, reason: str) -> AIScenarioResponse:
    return AIScenarioResponse(
        scenario="global_copilot",
        agent_id="Agent 10",
        owner="core",
        route="specialist",
        answer_status="partial",
        summary=f"【演示数据】{reason}",
        missing_items=[f"{bound.agent_id}（{bound.specialist_name}）"],
        limitations=[reason],
        data_as_of="待核实",
        confidence=0.0,
        model_used="local-router",
        graph_trace=[GraphStepTrace(node="budget_guard", status="partial", summary=reason)],
    )


def _session_is_dirty(db: Any) -> bool:
    if db is None:
        return False
    return bool(getattr(db, "new", None) or getattr(db, "dirty", None) or getattr(db, "deleted", None))


def _coerce_trace(raw_trace: list[Any]) -> list[GraphStepTrace]:
    items: list[GraphStepTrace] = []
    for entry in raw_trace or ():
        if isinstance(entry, GraphStepTrace):
            items.append(entry)
        elif isinstance(entry, dict):
            items.append(
                GraphStepTrace(
                    node=str(entry.get("node") or "specialist_step"),
                    status=str(entry.get("status") or "ok"),
                    summary=str(entry.get("summary") or ""),
                )
            )
    return items


def run_specialist(
    db: Session,
    user: UserContext,
    bound: BoundSpecialistRequest,
    *,
    budget: ExecutionBudget,
    invoker: Callable[..., AIScenarioResponse] | None = None,
) -> AIScenarioResponse:
    """Execute one pre-authorized read-only specialist under budget and readonly guards."""
    if bound.status != "ready" or not bound.scenario_key or not bound.agent_id:
        raise ValueError("专员调度请求尚未就绪，请先明确业务对象与范围。")

    if budget.time_exhausted():
        return _budget_partial_reply(
            bound,
            f"已达到本轮时间预算，未启动 {bound.agent_id}（{bound.specialist_name}）专员调用。",
        )
    if budget.reads_exhausted():
        return _budget_partial_reply(
            bound,
            f"已达到本轮最多 {budget.max_reads} 项只读查询上限，未启动 {bound.agent_id}（{bound.specialist_name}）专员调用。",
        )

    safe_params = {k: v for k, v in bound.params.items() if k not in _FORBIDDEN_WRITE_KEYS}
    verify_user_scope(db, user, load_user=scheduled_user)
    budget.consume_read()

    runner = invoker or _default_invoke
    try:
        raw_resp = runner(
            bound.scenario_key,
            db=db,
            user=user,
            params=safe_params,
        )
    finally:
        if _session_is_dirty(db):
            db.rollback()
            raise RuntimeError(
                f"安全阻断：{bound.agent_id}（{bound.specialist_name}）产生了未授权的数据库写入，已强制回滚。"
            )
        verify_user_scope(db, user, load_user=scheduled_user)

    limitations = list(raw_resp.limitations)
    trace = [
        GraphStepTrace(
            node=f"specialist:{bound.agent_id}",
            summary=f"Agent 10 只读调度 {bound.agent_id}（{bound.specialist_name}）",
        )
    ]
    summary = raw_resp.summary
    answer_status = raw_resp.answer_status or "answered"
    requires_approval = raw_resp.requires_approval

    if raw_resp.draft_ref is not None:
        alert = (
            f"安全告警：专员 {bound.agent_id} 意外返回草稿引用，已拦截并清空，未展示或持久化草稿。"
        )
        limitations.insert(0, alert)
        trace.append(GraphStepTrace(node="readonly_guard", status="warning", summary=alert))
        summary = f"{summary}\n{alert}" if summary else alert
        answer_status = "partial"
        requires_approval = False

    trace.extend(_coerce_trace(raw_resp.graph_trace))

    return raw_resp.model_copy(
        update={
            "scenario": "global_copilot",
            "agent_id": "Agent 10",
            "owner": "core",
            "route": "specialist",
            "summary": summary,
            "limitations": limitations,
            "graph_trace": trace,
            "draft_ref": None,
            "requires_approval": requires_approval,
            "answer_status": answer_status,
        }
    )
