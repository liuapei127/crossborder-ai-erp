"""Unified V4 IntentIR router.

Encapsulates canary guards, zero-model SQL follow-up short-circuiting,
single-pass IntentIR parsing, and deterministic binder dispatch for:
  1. Single-SKU stock / replenishment (Slice 1: ir_binder)
  2. Four-domain read-only SQL aggregate/ranking/threshold queries (Slice 2: ir_sql_binder)
  3. Single-SKU sales / ads metrics (Slice 3: ir_metric_binder)
  4. Global operational patrol and morning brief (Agent 11)
  5. Cross-specialist comprehensive diagnosis & what-if simulation (Stage 2: diagnostic)
  6. Controlled read-only single-domain specialist delegation (Stage 4: specialist_hub)

Strictly acyclic: never imports orchestrator.py.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, SessionTransactionOrigin

from app.ai import chat_history
from app.ai.runtime import (
    ExecutionBudget,
    HarnessAudit,
    StopRecord,
    get_active_tool_tracker,
)
from app.ai.schemas import AIScenarioResponse, GraphStepTrace, StockMetric
from app.core.config import settings
from app.core.security import UserContext
from app.domains.procurement.service import decision_day
from app.models.entities import Listing, SKU, Store, Warehouse

from . import answer_modes, intent, nl2sql
from .diagnostic import BoundDiagnosticRequest, bind_diagnostic_ir, run_diagnostic
from .intent_ir import IntentIR, parse_intent_ir
from .ir_binder import _SITES, bind_stock_or_restock_ir
from .ir_metric_binder import BoundMetricQuery, bind_metric_ir
from .ir_sql_binder import _scope, bind_sql_ir
from .specialist_hub import BoundSpecialistRequest, bind_specialist_ir, run_specialist
from .metrics import requested_stores
from .planning import GUIDANCE, sku_codes, warehouse_ids

_GLOBAL_BRIEF_RE = re.compile(
    r"经营危机|经营风险|经营隐患|经营晨报|经营早报|经营概览|晨报|"
    r"(?:隐藏|潜在|潜伏|未发现).{0,6}(?:危机|风险|隐患|问题)|"
    r"全(?:店|局|盘|站|公司).{0,8}(?:危机|风险|隐患|巡检|排查|体检|概览)|"
    r"隐患排查|全局风险|最该盯|最头疼|优先关注|重点关注|最该关注",
    re.I,
)
_BRIEF_POLICY_RE = re.compile(
    r"手册|知识库|制度|SOP|流程|公式|口径|定义|怎么算|如何处理|怎么处理",
    re.I,
)
_PRIORITY_REPORT_RE = re.compile(
    r"(?:处理|选出|跟进).{0,8}(?:件事|问题|项).*(?:紧急|断货|负责|指标)|"
    r"(?:今天|经营|公司).*(?:最紧急|最值得|优先处理|优先跟进).{0,8}(?:件事|问题|项|哪些事)",
    re.I,
)

_STRIPPED_PARAM_KEYS = frozenset(
    {
        "question",
        "sku_code",
        "store_id",
        "warehouse_id",
        "active_metric",
        "_stock_metric",
        "_stock_window_source",
        "sales_window_days",
        "target_cover_days",
    }
)


def _budget_exhausted_reply(
    budget: ExecutionBudget,
    code: str,
    reason: str,
    *,
    read_attempts: int = 0,
) -> AIScenarioResponse:
    stop = StopRecord(code=code, reason=reason, partial_preserved=False)
    reply = intent.local(reason)
    tracker = get_active_tool_tracker()
    stats = tracker.snapshot() if tracker is not None else None
    audit = HarnessAudit(
        stop_code=stop.code,
        stop_reason=stop.reason,
        scheduled_steps=0,
        read_attempts=read_attempts,
        tool_calls=stats["total_calls"] if stats is not None else 0,
        deduped_reads=0,
        auto_advances=0,
        auto_finishes=0,
        model_calls_observed=budget.model_calls_used(),
        failed_attempts=stats["failed_calls"] if stats is not None else 0,
        timeout_attempts=stats["timeout_calls"] if stats is not None else 0,
        elapsed_ms=budget.elapsed_ms(),
        partial_preserved=False,
    )
    budget.last_audit = audit
    reply.graph_trace.append(audit.to_trace(answer_status=reply.answer_status))
    return reply


def stock_context_question(
    q: str,
    sku_code: str,
    store_id: str | None,
    warehouse_code: str | None,
    *,
    active_metric: StockMetric | None = None,
) -> str:
    site = {"store-amz-us": "美国站", "store-amz-uk": "英国站"}.get(store_id or "", "")
    parts = [part for part in (site, sku_code, warehouse_code) if part]
    if active_metric == StockMetric.AVERAGE_AGE:
        parts.append("分仓库存和平均库龄" if not warehouse_code else "库存和平均库龄")
    elif active_metric == StockMetric.INBOUND:
        parts.append("分仓在途和可用库存" if not warehouse_code else "在途和可用库存")
    elif active_metric == StockMetric.COVERAGE_DAYS:
        parts.append("分仓库存还够卖几天" if not warehouse_code else "可售库存还够卖几天")
    elif active_metric == StockMetric.AVAILABLE:
        parts.append("分仓库存" if not warehouse_code else "可用库存")
    elif not warehouse_code:
        # Explicitly use multi-warehouse wording on site switch so legacy short-term
        # state can never carry over an invalidated warehouse from the previous site.
        parts.append("分仓库存")
    else:
        parts.append("可用库存")
    return " ".join(parts)


def build_ir_data_context(db: Session, user: UserContext, *, max_skus: int = 40) -> dict[str, Any]:
    """Project only visible identifiers. The execution binders still recheck every reference."""
    limit = max(0, max_skus)
    with db.no_autoflush:
        stores = select(Store.id, Store.marketplace, Store.store_code, Store.store_name, Store.currency).where(
            Store.status == "active", Store.marketplace.in_(_SITES)
        )
        if user.role != "admin" and "*" not in user.allowed_store_ids:
            stores = stores.where(Store.id.in_(user.allowed_store_ids))
        authorized = [
            store for store in db.execute(stores.order_by(Store.store_code, Store.id))
            if user.can_access_store(store.id)
        ]
        store_ids = [store.id for store in authorized]

        warehouses = []
        if user.role == "admin" or user.can_access_module("inventory"):
            stmt = select(Warehouse.id, Warehouse.code, Warehouse.name, Warehouse.warehouse_type).where(
                Warehouse.status == "active"
            ).order_by(Warehouse.code)
            warehouses = [
                {"code": wh.code, "name": wh.name, "type": wh.warehouse_type}
                for wh in db.execute(stmt) if user.can_access_warehouse(wh.id)
            ]

        skus = []
        truncated = False
        if store_ids and (user.role == "admin" or user.can_access_module("catalog")):
            # Collapse multiple listings/sites before LIMIT. One extra SKU detects truncation.
            site_flags = [func.max(case((Store.marketplace == site, 1), else_=0)) for site in _SITES]
            catalog = (
                select(SKU.sku_code, SKU.title, *site_flags)
                .join(Listing, Listing.sku_id == SKU.id)
                .join(Store, Store.id == Listing.store_id)
                .where(SKU.status == "active", Listing.listing_status == "active", Listing.store_id.in_(store_ids))
                .group_by(SKU.sku_code, SKU.title)
                .order_by(SKU.sku_code)
                .limit(limit + 1)
            )
            for code, title, *flags in db.execute(catalog):
                if len(skus) == limit:
                    truncated = True
                    break
                skus.append({
                    "sku_code": code,
                    "title": title,
                    "sites": [site for site, present in zip(_SITES, flags) if present],
                })

    return {
        "business_day": decision_day().isoformat(),
        "stores": [
            {"site": s.marketplace, "store_code": s.store_code, "store_name": s.store_name, "currency": s.currency}
            for s in authorized
        ],
        "warehouses": warehouses,
        "skus": skus,
        "catalog_truncated": truncated,
    }


def _v4_turns_summary(turns: list[dict]) -> list[dict[str, str]]:
    """Send recent questions in chronological order. Keep answers and bindings server-side."""
    return [
        {"question": question[:240]}
        for turn in reversed(turns[:4])
        if (question := str(turn.get("question") or "").strip())
    ]


def _v4_restock_question(
    sku_code: str,
    store_id: str | None,
    warehouse_code: str | None,
) -> str:
    site = {"store-amz-us": "美国站", "store-amz-uk": "英国站"}.get(store_id or "", "")
    parts = [part for part in (site, sku_code, warehouse_code) if part]
    parts.append("测算补货")
    return " ".join(parts)


def _check_and_consume_read(budget: ExecutionBudget) -> AIScenarioResponse | None:
    if budget.time_exhausted():
        return _budget_exhausted_reply(budget, "time_budget", "已达到本轮时间预算，未启动新的查询，请稍后重试。")
    if budget.reads_exhausted():
        return _budget_exhausted_reply(
            budget, "read_budget", f"已达到本轮最多 {budget.max_reads} 项只读查询上限，未启动新的查询。"
        )
    budget.consume_read()
    return None


def _try_sql_followup_short_circuit(
    db: Session,
    user,
    params: dict,
    q: str,
    permission_error,
    budget: ExecutionBudget,
    last: dict | None,
    *,
    sql_followup_runner=None,
) -> AIScenarioResponse | None:
    """Short-circuit SQL scope/window follow-ups with zero LLM calls."""
    if not isinstance(last, dict):
        return None
    if last.get("scope") and last.get("scope") != chat_history.scope_key(user):
        return None
    previous = last.get("demo_scope") or {}
    if previous.get("domain") != "sql":
        return None

    try:
        next_q, next_params, follow = intent.continue_sql(q, params, last)
    except ValueError as exc:
        return intent.local(str(exc))
    if not follow:
        return None

    if denial := permission_error(db, user, next_q, next_params.get("sku_code")):
        return intent.local(denial, denied=True)
    if any(not user.can_access_warehouse(w) for w in warehouse_ids(next_q)):
        return intent.local("当前岗位无权查询该仓库。", denied=True)

    if blocked := _check_and_consume_read(budget):
        return blocked

    runner = sql_followup_runner or intent.sql_result
    try:
        result = runner(db, user, next_params, next_q, True, previous)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except ValueError as exc:
        return intent.local(str(exc))

    if not result.success or result.answer_status == "denied":
        return result

    result.graph_trace.insert(
        0,
        GraphStepTrace(
            node="v4_intent_ir",
            summary="V4 SQL 续问零模型直连（沿用已校验逻辑查询并重新授权）",
        ),
    )
    return result


def _apply_v4_sql_ir(
    db: Session,
    user,
    params: dict,
    q: str,
    ir: IntentIR,
    *,
    budget: ExecutionBudget,
    ir_model: str | None = None,
    sql_runner=None,
) -> AIScenarioResponse | None:
    """Bind and execute a single-view SQL aggregate/ranking IntentIR without a second LLM call."""
    try:
        bound = bind_sql_ir(db, user, ir, question=q, params=params)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)

    if bound.status == "fallback":
        return None

    if bound.status == "clarify":
        reply = intent.local(bound.clarify_message, refused=bool(ir.is_write_request))
        if ir_model:
            reply.model_used = ir_model
        reply.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                status="refused" if ir.is_write_request else "clarify",
                summary=f"V4 IntentIR(sql/{','.join(ir.domains) or 'none'}) -> {bound.clarify_message}",
            ),
        )
        return reply

    if blocked := _check_and_consume_read(budget):
        return blocked

    scoped = dict(params)
    for key in ("store_id", "warehouse_id", "sku_code", "sales_window_days"):
        value = getattr(bound, key)
        if value is not None:
            scoped[key] = value

    runner = sql_runner or nl2sql.answer
    try:
        result = runner(db, user, scoped, bound.question, logical=bound.logical_sql, ir=ir)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except ValueError as exc:
        return intent.local(str(exc))

    if not result.success or result.answer_status == "denied":
        return result

    if result.sql_result:
        filters = {
            k: scoped[k]
            for k in ("store_id", "sku_code", "warehouse_id", "sales_window_days")
            if scoped.get(k)
        }
        template = nl2sql.normalize_question(bound.question)
        code = next(iter(sku_codes(template)), filters.get("sku_code"))
        intent.remember(
            user,
            scoped,
            bound.question,
            dict(filters, sku_code=code),
            dict(domain="sql", template=template, filters=filters, logical=result.sql_result.sql),
        )

    if ir_model and result.model_used == "validated-query":
        result.model_used = ir_model
    detail_parts = [f"{k}={v}" for k, v in bound.sources.items()]
    result.graph_trace.insert(
        0,
        GraphStepTrace(
            node="v4_intent_ir",
            summary=f"V4 IntentIR(sql/{bound.view_name}) 直连编译通过（{'，'.join(detail_parts) or 'default'}）",
        ),
    )
    return result


def _apply_v4_metric_ir(
    db: Session,
    user,
    params: dict,
    q: str,
    ir: IntentIR,
    *,
    execute,
    budget: ExecutionBudget,
    ir_model: str | None = None,
) -> AIScenarioResponse | None:
    """Bind and execute a Slice 3 single-SKU sales/ads IntentIR under active ExecutionBudget."""
    try:
        bound: BoundMetricQuery = bind_metric_ir(db, user, ir, question=q, params=params)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)

    if bound.status == "fallback":
        return None

    if bound.status == "clarify":
        reply = intent.local(bound.clarify_message, refused=bool(ir.is_write_request))
        if ir_model:
            reply.model_used = ir_model
        reply.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                status="refused" if ir.is_write_request else "clarify",
                summary=f"V4 IntentIR(metric/{','.join(ir.domains) or 'none'}) -> {bound.clarify_message}",
            ),
        )
        return reply

    if blocked := _check_and_consume_read(budget):
        return blocked

    clean_args = {k: v for k, v in params.items() if k not in _STRIPPED_PARAM_KEYS}
    if bound.sku_code is not None:
        clean_args["sku_code"] = bound.sku_code
    if bound.store_id is not None:
        clean_args["store_id"] = bound.store_id
    if bound.sales_window_days is not None:
        clean_args["sales_window_days"] = bound.sales_window_days
    clean_args["question"] = bound.question

    result = execute(db, user, clean_args, (bound.domain, None))
    if not result.success or result.answer_status == "denied":
        return result

    detail_parts = [f"{k}={v}" for k, v in bound.sources.items()]
    result.graph_trace.insert(
        0,
        GraphStepTrace(
            node="v4_intent_ir",
            summary=f"V4 IntentIR(metric/{bound.tool}) 核验通过（{'，'.join(detail_parts) or 'default'}）",
        ),
    )
    return result


def _is_global_brief_ir(ir: IntentIR, q: str, params: dict) -> bool:
    """Identify global operational crisis / morning-brief IntentIRs without hijacking single-SKU diagnostics."""
    if (
        ir.is_write_request
        or ir.task_kind not in {"diagnostic", "fact_query"}
        or ir.has_condition
        or ir.condition_threshold_days is not None
        or ir.filters
        or ir.group_by
        or ir.top_n is not None
        or ir.sql_metrics
        or params.get("query_mode")
        or GUIDANCE.search(q)
        or _BRIEF_POLICY_RE.search(q)
    ):
        return False
    compact = re.sub(r"\s+", "", q)
    if _PRIORITY_REPORT_RE.search(compact):
        return False
    if ir.domains == ["brief"]:
        return True
    has_product_scope = bool(
        ir.sku_codes or ir.product_names or sku_codes(q) or params.get("sku_code")
    )
    return (
        not has_product_scope
        and len(ir.domains) >= 2
        and bool(_GLOBAL_BRIEF_RE.search(compact))
    )


def _apply_v4_brief_ir(
    db: Session,
    user,
    params: dict,
    q: str,
    ir: IntentIR,
    *,
    execute,
    budget: ExecutionBudget,
    ir_model: str | None = None,
) -> AIScenarioResponse | None:
    """Bind and execute global operational crisis patrol / morning brief (Agent 11)."""
    if not _is_global_brief_ir(ir, q, params):
        return None

    try:
        user.require_scenario("morning_brief")
    except PermissionError:
        return intent.local("当前岗位无权查询经营晨报。", denied=True)
    if not (user.can_view_cost and user.can_view_money):
        return intent.local("经营晨报需要金额和成本权限。", denied=True)

    def clarify(message: str) -> AIScenarioResponse:
        reply = intent.local(message)
        if ir_model:
            reply.model_used = ir_model
        reply.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                status="clarify",
                summary=f"V4 IntentIR(brief/{','.join(ir.domains) or 'brief'}) -> {message}",
            ),
        )
        return reply

    # Reconcile page, question and catalog candidates just like the single-domain binders.
    # Agent 11 accepts store/SKU only. Never silently widen an unresolved filter.
    try:
        entities = _scope(db, user, ir, params, q, {})
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except ValueError as exc:
        return clarify(str(exc))
    if ir.ambiguities or len(ir.product_names) > 1:
        return clarify("请明确单个内部 SKU，或去掉商品条件查看全店经营晨报。")
    if entities["warehouse_id"]:
        return clarify("经营晨报不支持按仓库筛选，请改按店铺或商品查询。")
    store_id = entities["store_id"]

    page_days = params.get("sales_window_days")
    if page_days is not None and type(page_days) is not int:
        return clarify("请使用整数指定统计天数。")
    if page_days is not None and ir.sales_window_days is not None and page_days != ir.sales_window_days:
        return clarify("请指定一个一致的统计周期。")
    days = page_days if page_days is not None else ir.sales_window_days
    if days is not None and days not in (7, 14, 30):
        return clarify("经营晨报支持近 7、14 或 30 天。")

    if blocked := _check_and_consume_read(budget):
        return blocked

    clean_args = {k: v for k, v in params.items() if k not in _STRIPPED_PARAM_KEYS}
    if store_id is not None:
        clean_args["store_id"] = store_id
    if entities["sku_code"]:
        clean_args["sku_code"] = entities["sku_code"]
    if days is not None:
        clean_args["sales_window_days"] = days
    clean_args["question"] = q

    result = execute(db, user, clean_args, ("brief", None))
    if not result.success or result.answer_status == "denied":
        return result

    scope_parts = []
    if store_id:
        scope_parts.append(f"store_id={store_id}")
    if clean_args.get("sku_code"):
        scope_parts.append(f"sku_code={clean_args['sku_code']}")
    scope_parts.append(f"days={days or 7}")
    result.graph_trace.insert(
        0,
        GraphStepTrace(
            node="v4_intent_ir",
            summary=f"V4 IntentIR(brief/Agent 11) 核验通过（{'，'.join(scope_parts)}）",
        ),
    )
    return result


def _apply_v4_diagnostic_ir(
    db: Session,
    user,
    params: dict,
    q: str,
    ir: IntentIR,
    *,
    last: dict | None = None,
    budget: ExecutionBudget,
    ir_model: str | None = None,
    diagnostic_runner=None,
) -> AIScenarioResponse | None:
    """Bind and execute a Stage 2 comprehensive diagnostic or what-if simulation IntentIR."""
    try:
        bound: BoundDiagnosticRequest = bind_diagnostic_ir(
            db, user, ir, question=q, params=params, last=last
        )
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)

    if bound.status == "fallback":
        return None

    if bound.status == "clarify":
        reply = intent.local(bound.clarify_message, refused=bool(ir.is_write_request))
        if ir_model:
            reply.model_used = ir_model
        reply.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                status="refused" if ir.is_write_request else "clarify",
                summary=f"V4 IntentIR(diagnostic/{','.join(ir.domains) or 'none'}) -> {bound.clarify_message}",
            ),
        )
        return reply

    # run_diagnostic manages per-tool budget checks and consume_read() internally.
    runner = diagnostic_runner or run_diagnostic
    try:
        result = runner(db, user, bound, params=params, budget=budget)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except ValueError as exc:
        return intent.local(str(exc))

    if not result.success or result.answer_status == "denied":
        return result

    if (
        bound.kind == "comprehensive"
        and result.success
        and result.answer_status == "answered"
        and result.evidence
        and diagnostic_runner is None
        and settings.channel_status in ("bailian_demo", "bailian", "mock")
    ):
        can_ask, _, _ = budget.can_ask(mark_blocked=True)
        if can_ask:
            result = answer_modes.review(db, user, q, result)
        else:
            result.graph_trace.append(
                GraphStepTrace(
                    node="decision_review",
                    status="fallback",
                    summary="已达到本轮执行预算，跳过经营建议复核并保留已核对事实",
                )
            )

    result.graph_trace.insert(
        0,
        GraphStepTrace(
            node="v4_intent_ir",
            summary=f"V4 IntentIR(diagnostic/{bound.kind}) 核验通过（{','.join(bound.domains) or 'what_if'}）",
        ),
    )
    return result


def _apply_v4_specialist_ir(
    db: Session,
    user,
    params: dict,
    q: str,
    ir: IntentIR,
    *,
    budget: ExecutionBudget,
    ir_model: str | None = None,
    specialist_runner=None,
) -> AIScenarioResponse | None:
    """Bind and execute a Stage 4 single-domain read-only specialist IntentIR."""
    try:
        bound: BoundSpecialistRequest = bind_specialist_ir(
            db, user, ir, question=q, params=params
        )
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)

    if bound.status == "fallback":
        return None

    if bound.status == "clarify":
        reply = intent.local(bound.clarify_message, refused=bool(ir.is_write_request))
        if ir_model:
            reply.model_used = ir_model
        reply.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                status="refused" if ir.is_write_request else "clarify",
                summary=f"V4 IntentIR(specialist/{','.join(ir.domains) or 'none'}) -> {bound.clarify_message}",
            ),
        )
        return reply

    # Specialist agents perform their own synthesis; do not invoke answer_modes.review again.
    runner = specialist_runner or run_specialist
    try:
        result = runner(db, user, bound, budget=budget)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except ValueError as exc:
        return intent.local(str(exc))

    if not result.success or result.answer_status == "denied":
        return result

    detail_parts = [f"{k}={v}" for k, v in bound.sources.items()]
    result.graph_trace.insert(
        0,
        GraphStepTrace(
            node="v4_intent_ir",
            summary=f"V4 IntentIR(specialist/{bound.agent_id}) 核验通过（{'，'.join(detail_parts) or 'default'}）",
        ),
    )
    return result


def _is_pure_policy_ir(ir: IntentIR, params: dict) -> bool:
    """Return True when IntentIR clearly asks a conceptual/policy question with no live entity scope."""
    return (
        ir.task_kind == "method_policy"
        and not ir.is_write_request
        and not ir.sku_codes
        and not ir.product_names
        and not ir.sites
        and not ir.warehouses
        and ir.sales_window_days is None
        and ir.target_cover_days is None
        and ir.condition_threshold_days is None
        and not ir.has_condition
        and not ir.filters
        and not ir.group_by
        and not ir.sql_metrics
        and ir.top_n is None
        and ir.sort_dir is None
        and ir.agg is None
        and not ir.singular_extreme
        and not params.get("sku_code")
        and not params.get("store_id")
        and not params.get("warehouse_id")
    )


def apply_v4_ir(
    db: Session,
    user,
    params: dict,
    q: str,
    ir: IntentIR,
    *,
    turns: list[dict],
    execute,
    budget: ExecutionBudget,
    ir_model: str | None = None,
    last: dict | None = None,
    sql_runner=None,
    diagnostic_runner=None,
    specialist_runner=None,
) -> AIScenarioResponse | None:
    """Bind and execute Slice 1 (stock/restock), Slice 2 (SQL), Slice 3 (sales/ads), Stage 2 diagnostic, or Stage 4 specialist IntentIR."""
    if ir.is_write_request:
        msg = "此入口仅支持只读查询和补货测算，未执行写入或创建草稿。"
        reply = intent.local(msg, refused=True)
        if ir_model:
            reply.model_used = ir_model
        reply.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                status="refused",
                summary=f"V4 IntentIR({ir.task_kind}/{','.join(ir.domains) or 'none'}) -> {msg}",
            ),
        )
        return reply

    if _is_pure_policy_ir(ir, params):
        if blocked := _check_and_consume_read(budget):
            return blocked
        result = execute(db, user, params, ("policy", None))
        if not result.success or result.answer_status == "denied":
            return result
        if ir_model and result.model_used == "local-router":
            result.model_used = ir_model
        result.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                summary=f"V4 IntentIR(method_policy/{','.join(ir.domains) or 'policy'}) -> 知识库口径查询",
            ),
        )
        return result

    try:
        bound = bind_stock_or_restock_ir(
            db,
            user,
            ir,
            question=q,
            params=params,
            turns=turns,
        )
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)

    if bound.status == "fallback":
        sql_resp = _apply_v4_sql_ir(
            db,
            user,
            params,
            q,
            ir,
            budget=budget,
            ir_model=ir_model,
            sql_runner=sql_runner,
        )
        if sql_resp is not None:
            return sql_resp
        metric_resp = _apply_v4_metric_ir(
            db,
            user,
            params,
            q,
            ir,
            execute=execute,
            budget=budget,
            ir_model=ir_model,
        )
        if metric_resp is not None:
            return metric_resp
        brief_resp = _apply_v4_brief_ir(
            db,
            user,
            params,
            q,
            ir,
            execute=execute,
            budget=budget,
            ir_model=ir_model,
        )
        if brief_resp is not None:
            return brief_resp
        diag_resp = _apply_v4_diagnostic_ir(
            db,
            user,
            params,
            q,
            ir,
            last=last,
            budget=budget,
            ir_model=ir_model,
            diagnostic_runner=diagnostic_runner,
        )
        if diag_resp is not None:
            return diag_resp
        return _apply_v4_specialist_ir(
            db,
            user,
            params,
            q,
            ir,
            budget=budget,
            ir_model=ir_model,
            specialist_runner=specialist_runner,
        )

    if bound.status == "clarify":
        reply = intent.local(bound.clarify_message, refused=bool(ir.is_write_request))
        if ir_model:
            reply.model_used = ir_model
        reply.graph_trace.insert(
            0,
            GraphStepTrace(
                node="v4_intent_ir",
                status="refused" if ir.is_write_request else "clarify",
                summary=f"V4 IntentIR({ir.task_kind}/{','.join(ir.domains) or 'none'}) -> {bound.clarify_message}",
            ),
        )
        return reply

    if blocked := _check_and_consume_read(budget):
        return blocked

    warehouse_code = None
    if bound.warehouse_id:
        wh = db.get(Warehouse, bound.warehouse_id)
        warehouse_code = wh.code if wh else None

    clean_args = {k: v for k, v in params.items() if k not in _STRIPPED_PARAM_KEYS}
    clean_args["sku_code"] = bound.sku_code
    if bound.store_id is not None:
        clean_args["store_id"] = bound.store_id
    if bound.warehouse_id is not None:
        clean_args["warehouse_id"] = bound.warehouse_id

    if bound.tool == "get_replenishment_calculation":
        clean_args["question"] = _v4_restock_question(
            bound.sku_code, bound.store_id, warehouse_code
        )
        result = execute(db, user, clean_args, ("restock", None))
    else:
        metric = bound.stock_metric or StockMetric.AVAILABLE
        clean_args["_stock_metric"] = metric
        if bound.sales_window_days is not None:
            clean_args["sales_window_days"] = bound.sales_window_days
        raw_window_src = bound.sources.get("sales_window_days")
        if raw_window_src == "ir":
            clean_args["_stock_window_source"] = "question"
        elif raw_window_src in {"page", "previous_turn"}:
            clean_args["_stock_window_source"] = raw_window_src
        elif metric == StockMetric.COVERAGE_DAYS:
            clean_args["_stock_window_source"] = "default"
        clean_args["question"] = stock_context_question(
            q, bound.sku_code, bound.store_id, warehouse_code, active_metric=metric
        )
        result = execute(db, user, clean_args, ("stock", None))

    if not result.success or result.answer_status == "denied":
        return result

    detail_parts = [f"{k}={v}" for k, v in bound.sources.items()]
    result.graph_trace.insert(
        0,
        GraphStepTrace(
            node="v4_intent_ir",
            summary=f"V4 IntentIR({ir.task_kind}/{bound.tool}) 核验通过（{'，'.join(detail_parts) or 'default'}）",
        ),
    )
    return result


def _can_defer_cost_denial_for_partial_diagnostic(
    db: Session,
    user,
    q: str,
    params: dict,
    denial: str,
) -> bool:
    """Allow partial-permission multi-domain diagnosis only when store/warehouse/SKU scope is fully authorized."""
    if denial != "无成本查看权，不能查询采购成本或利润。":
        return False
    stores = requested_stores(q, params.get("store_id"))
    if any(not user.can_access_store(s) for s in stores):
        return False
    if any(not user.can_access_warehouse(w) for w in warehouse_ids(q)):
        return False
    codes = set(sku_codes(q))
    if params.get("sku_code"):
        codes.add(str(params["sku_code"]).strip().upper())
    if not codes:
        return False
    if user.role != "admin" and "*" not in user.allowed_store_ids:
        for code in codes:
            listed = db.scalar(
                select(Listing.id)
                .join(SKU, SKU.id == Listing.sku_id)
                .where(SKU.sku_code == code, Listing.store_id.in_(user.allowed_store_ids))
                .limit(1)
            )
            if listed is None:
                return False
    has_other_authorized_domain = (
        bool(re.search(r"库存|在途|补货", q)) and user.can_access_module("inventory")
    ) or (
        bool(re.search(r"广告|预算|acos|roas", q, re.I))
        and user.can_access_module("ads")
        and user.can_view_money
    )
    return has_other_authorized_domain


def try_handle(
    db: Session,
    user,
    params: dict,
    q: str,
    load_turns,
    execute,
    permission_error,
    budget: ExecutionBudget,
    *,
    last: dict | None = None,
    sql_followup_runner=None,
    sql_runner=None,
    specialist_runner=None,
) -> AIScenarioResponse | None:
    """Default-ON V4 unified IntentIR entry (Slices 1-3 + Stage 2 diagnostic + zero-model SQL follow-up)."""
    if not (
        settings.copilot_v4_ir_enabled
        and settings.copilot_demo_router
        and user.explicit_identity
        and settings.channel_status in ("bailian_demo", "mock", "bailian")
    ):
        return None
    if len(q) > 1200 or intent.WRITE.search(q.rstrip("。！! ")):
        return None
    if any(not user.can_access_warehouse(w) for w in warehouse_ids(q)):
        return intent.local("当前岗位无权查询该仓库。", denied=True)
    deferred_denial: str | None = None
    if denial := permission_error(db, user, q, params.get("sku_code")):
        if _can_defer_cost_denial_for_partial_diagnostic(db, user, q, params, denial):
            deferred_denial = denial
        else:
            return intent.local(denial, denied=True)

    if deferred_denial is None:
        if sql_followup := _try_sql_followup_short_circuit(
            db,
            user,
            params,
            q,
            permission_error,
            budget,
            last,
            sql_followup_runner=sql_followup_runner,
        ):
            return sql_followup

    if budget.reads_exhausted():
        if deferred_denial:
            return intent.local(deferred_denial, denied=True)
        return _budget_exhausted_reply(
            budget, "read_budget", f"已达到本轮最多 {budget.max_reads} 项只读查询上限，未启动新的查询。"
        )
    if not budget.can_ask(mark_blocked=True)[0] or db.new or db.dirty or db.deleted:
        return intent.local(deferred_denial, denied=True) if deferred_denial else None
    loaded_turns = load_turns()
    data_context = build_ir_data_context(db, user)
    # As in intent.predict, release the read connection while waiting for inference.
    # Leave explicit transactions and savepoints under the caller's control.
    transaction = db.get_transaction()
    if transaction and transaction.origin == SessionTransactionOrigin.AUTOBEGIN and not db.in_nested_transaction():
        db.rollback()
    ir, ir_model, _ = parse_intent_ir(
        q,
        turns_summary=_v4_turns_summary(loaded_turns),
        page_filters=params,
        data_context=data_context,
    )
    if ir is None:
        return intent.local(deferred_denial, denied=True) if deferred_denial else None
    if getattr(settings, "copilot_local_classifier_mode", "off") != "off":
        try:
            from app.ai.learning.shadow_router import observe_shadow

            observe_shadow(
                question=q,
                actual_task_kind=ir.task_kind,
                actual_domains=list(ir.domains),
                trace_id=str(params.get("_trace_id") or ""),
                model_used=ir_model or "",
            )
        except Exception:
            pass
    result = apply_v4_ir(
        db,
        user,
        params,
        q,
        ir,
        turns=loaded_turns,
        execute=execute,
        budget=budget,
        ir_model=ir_model,
        last=last,
        sql_runner=sql_runner,
        specialist_runner=specialist_runner,
    )
    if result is None and deferred_denial:
        return intent.local(deferred_denial, denied=True)
    return result
