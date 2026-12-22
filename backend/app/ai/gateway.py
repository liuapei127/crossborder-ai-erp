from __future__ import annotations

"""
【核心底座】统一 AI Gateway（严格对齐资料包 07：AI 服务架构与接口协议）：
- POST /api/ai/scenarios/{scenario_key} : 执行任意注册的 12 个 Agent
- POST /api/ai/chat                     : 全局 Copilot（Agent 10 LangGraph 路由图）
- GET  /api/ai/chat/sessions            : 当前用户可恢复的 Copilot 历史会话
- GET  /api/ai/chat/sessions/{id}       : 读取指定历史会话的轮次与引用
- GET  /api/ai/knowledge/search         : Hybrid RAG（BM25 + 向量 RRF）检索接口
- GET  /api/ai/drafts                   : 查看待审批/已审批 AI 操作草稿
- POST /api/ai/drafts/{id}/approve      : 人工审批草稿，恢复 LangGraph HITL 线程并调用确定性业务 API 落库
- GET  /api/ai/traces                   : 查看全链路 AI 分析 Trace 记录
- GET  /api/ai/registry                 : 查看已注册的 12 个 Agent 与白名单 Tool Registry
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import time
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session

from app.domains.procurement import decision as replenishment
from app.domains.procurement.guards import PlanConflict, lock_skus
from app.domains.procurement.strategy import StrategyOptions
from app.domains.procurement.offers import Adoption
from app.domains.procurement import adoption
from app.domains.procurement.supplier_evaluation.contracts import parse_supplier_request
from app.ai.agents.inventory.eta_investigation.contracts import parse_logistics_request, validate_logistics_extra
from app.ai import chat_history
from app.ai.copilot.effect_review import collect_copilot_effect_reviews, verify_handoff_plan
from app.ai.agents.finance_rma.profit_contracts import ProfitInput, parse_profit_request, validate_question
from app.ai.agents import register_all_agents_and_tools
from app.ai.graphs import register_all_graphs
from app.ai.graphs.copilot_graph import sku_in_scope
from app.ai.graphs.replenishment_graph import resume_replenishment_graph
from app.ai.learning import feedback_store
from app.ai.memory import check_rate_limit, clear_session_history, save_offer
from app.ai.rag.deadline import reads
from app.ai.rag.hybrid_rag import hybrid_rag
from app.ai.rag.library import catalog, current, search_library, visible
from app.ai.registry import agent_registry, tool_registry
from app.ai.runtime.observability import emit_trace
from app.ai.schemas import AIScenarioResponse
from app.core.audit import write_audit_log
from app.ai import meter, streaming
from app.core.config import BASE_DIR, settings
from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.procurement.service import (
    PurchaseUnitCost, create_purchase_order, require_recommendation_access, validate_unit_cost,
)
from app.models.entities import (
    AIActionDraft, AIAnalysis, AdCampaign, AdDaypartingPolicy, AdKeywordFact, HandoffTodo, Store, utcnow,
)

# Ensure all 5 members' tools + 12 Agents + 3 LangGraph workflows are registered
register_all_agents_and_tools()
register_all_graphs()

router = APIRouter(prefix="/api/ai", tags=["统一 AI Gateway · LangChain / LangGraph / RAG"])


class ScenarioRunRequest(BaseModel):
    query_mode: Literal["nl2sql"] | None = None
    listing_id: str | None = Field(None, min_length=1, max_length=64)
    msku: str | None = Field(None, min_length=1, max_length=64)
    asin: str | None = Field(None, min_length=1, max_length=32)
    version_label: str | None = Field(None, min_length=1, max_length=32)
    mode: Literal["diagnose", "create_draft"] | None = None
    strategy: StrategyOptions | None = None
    adoption: Adoption | None = None
    historical: bool = Field(False, strict=True)
    accept_overdue: bool = Field(False, strict=True)
    receiving_warehouse_id: str | None = Field(default=None, min_length=1, max_length=40)
    plan_hash: str | None = Field(default=None, max_length=64)
    request_key: str | None = Field(default=None, min_length=1, max_length=80)
    sku_code: str | None = None
    question: str | None = None
    store_id: str | None = None
    target_cover_days: int = 30
    sales_window_days: int = 7
    transit_days: int = 0  # validated by the deterministic service (0..90 -> HTTP 400)
    warehouse_id: str | None = None
    recommendation_id: str | None = None
    session_id: str | None = None
    supplier_id: str | None = None
    from_replenishment: bool | None = None
    required_qty: int | None = None
    required_delivery_date: date | None = None
    required_days: int | None = None
    target_stage: Literal["supplier_delivery", "domestic_arrival", "overseas_sellable"] | None = None
    currency: str | None = None
    budget: Decimal | None = None
    freight_per_unit: Decimal | None = None
    period_days: int | None = None
    as_of: date | None = None
    analysis_mode: Literal["auto", "quick", "rules"] | None = None
    extra: dict = Field(default_factory=dict)


class ChatRequest(BaseModel):
    query_mode: Literal["nl2sql"] | None = None
    question: str = Field(min_length=1)
    sku_code: str | None = None
    warehouse_id: str | None = None
    store_id: str | None = None
    sales_window_days: int | None = Field(default=None, ge=1, le=30)
    session_id: str | None = Field(default=None, max_length=64)


class CopilotHandoffVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sku_code: str = Field(min_length=1, max_length=64)
    store_id: str | None = Field(default=None, min_length=1, max_length=40)
    warehouse_id: str | None = Field(default=None, min_length=1, max_length=40)
    expected_plan_hash: str | None = Field(default=None, min_length=1, max_length=64)
    expected_qty: int | None = Field(default=None, ge=0)
    sales_window_days: int = 7
    target_cover_days: int = Field(default=30, ge=1, le=180)
    transit_days: int = Field(default=15, ge=0, le=90)


class CopilotFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=500)
    issue_stage: Literal["understanding", "retrieval", "metric", "explanation"]
    trace_id: str | None = Field(default=None, max_length=64)
    predicted_route: str | None = Field(default=None, max_length=64)
    comment: str = Field(default="", max_length=400)


class CopilotFeedbackReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    mother_topic_id: str | None = Field(default=None, max_length=48)
    task_kind: Literal[
        "fact_query", "method_policy", "hypothetical_calc", "diagnostic", "followup", "chat"
    ] | None = None
    domains: list[str] = Field(default_factory=list, max_length=5)
    note: str = Field(default="", max_length=400)


class DraftDecisionRequest(BaseModel):
    approved: bool = Field(strict=True)
    note: str = ""
    ordered_qty: int | None = Field(default=None, gt=0)
    supplier_id: str | None = None
    warehouse_id: str | None = None
    unit_cost: PurchaseUnitCost | None = None


def _record_trace(
    db: Session,
    *,
    user: UserContext,
    scenario: str,
    input_payload: dict,
    response: AIScenarioResponse,
    latency_ms: int,
) -> str:
    trace_id = response.trace_id or f"tr-{uuid.uuid4().hex[:12]}"
    response.trace_id = trace_id
    # A past trace must not serve cached excerpts after the document is withdrawn.
    managed = any(e.source_type == "rag_document" and e.source_id.startswith("kb_") for e in response.evidence)
    summary = "知识库检索记录 · 请按当前权限重新查询" if managed else response.summary
    stored_input = input_payload
    if scenario == 'inventory_health':
        stored_input = {k: v for k, v in input_payload.items() if k != 'question'}
    if scenario in {"listing_optimization", "profit_attribution", "smart_replenishment", "sales_anomaly", "ad_diagnosis", "return_insights", "supplier_evaluation", "logistics_eta_risk"}:
        stored_input = {k: v for k, v in input_payload.items() if k != "question"}
        stored_input["_role"] = user.role
    if scenario == chat_history.CHAT_SCENARIO:
        stored_input = {"question": input_payload.get("question"), "_role": user.role,
                        "_scope": chat_history.scope_key(user)}
        if input_payload.get("session_id"):
            stored_input["session_id"] = chat_history.clean_session_id(input_payload["session_id"])
            if settings.local_demo and not managed:
                # Preserve explicitly selected filters even when absent from the question.
                for key in ("store_id", "warehouse_id"):
                    if input_payload.get(key):
                        stored_input[key] = input_payload[key]
    trace_response = chat_history.placeholder(trace_id, summary) if managed else response
    if managed and scenario == chat_history.CHAT_SCENARIO and settings.local_demo:
        # Retain metadata only. Never archive the document text or its citations.
        trace_response.model_audit = response.model_audit
        trace_response.route = response.route
    if scenario == 'inventory_health':
        trace_response = response.model_copy(update={'stock_health': None})
    if scenario == "smart_replenishment" and response.decision and not managed:
        # MySQL TEXT is bounded. Keep scenario totals and evidence, not every point of each chart.
        trace_response = response.model_copy(deep=True)
        projection = trace_response.decision.get("projection")
        for case in (projection or {}).get("scenarios", []):
            case.pop("daily", None)
        strategy = trace_response.decision.get("strategy")
        if strategy:
            strategy.pop("routes", None)
            for offer in strategy.get("offers", []):
                cases = offer.pop("cases")
                if offer["best"] is not None:
                    offer["preferred_choice"] = cases[offer["best"]]["choice_id"]
            for case in strategy["cases"]:
                case.pop("details", None)
        for step in (trace_response.decision.get("investigation") or {}).get("steps", []):
            step.pop("events", None)  # The original supply events are already in decision.
    if scenario == 'morning_brief' and response.executive_brief:
        trace_response = response.model_copy(update={'executive_brief': {'id':response.executive_brief['id']},'evidence':[],'findings':[],'recommendations':[], 'graph_trace':[]})
    if scenario == "product_enrichment":
        from app.domains.catalog.product_review import compact
        trace_response = compact(response)
        stored_input = {k: input_payload.get(k) for k in ("sku_code", "store_id", "warehouse_id")}
    if not settings.local_demo:
        stored_input = {k: stored_input[k] for k in ('session_id', 'sku_code', 'store_id', 'warehouse_id') if k in stored_input}
        stored_input.update(_role=user.role, _scope=chat_history.scope_key(user))
        summary = '分析已完成，请按当前权限重新查询' if response.success else '请求未完成'
        # Keep only the review preconditions for the two human confirmation workflows.
        # Public history still receives a placeholder; no source text or raw model prompt.
        redacted = chat_history.placeholder(trace_id, summary)
        if scenario == "product_enrichment" and trace_response.product_analysis:
            report = trace_response.product_analysis
            for field in report["fields"].values():
                proof = field["proof"]
                if proof:
                    field["proof"] = {"kind": proof["kind"], "value": proof["value"],
                                      "digest": sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()}
            redacted.product_analysis = report
            redacted.data_as_of = response.data_as_of
        if scenario == "listing_optimization" and response.listing_analysis:
            from app.domains.catalog.listing_optimization.facts import digest
            source = response.listing_analysis
            redacted.listing_analysis = {k: source[k] for k in
                ("tools", "signals", "field_refs", "reasons", "risks", "changes")}
            redacted.listing_analysis["target_digest"] = digest(source["target"])
        trace_response = redacted
    response_json = trace_response.model_dump_json()
    if scenario == chat_history.CHAT_SCENARIO and len(response_json.encode()) > 65_535:
        # Large composite reports remain available live. Never truncate serialized JSON.
        summary = '本轮报告较长，请重新查询以获取完整记录。'
        compact = chat_history.placeholder(trace_id, summary)
        compact.model_audit = trace_response.model_audit
        response_json = compact.model_dump_json()
        trace_response = compact
    if scenario == chat_history.CHAT_SCENARIO and settings.local_demo and user.explicit_identity:
        # Only the gateway stamps accepted turns. Never take memory flags from request.extra.
        stored_input["_memory_kind"] = "skip"
        if (trace_response.success and trace_response.model_used != "history-redacted"
                and trace_response.answer_status in {"answered", "partial"}):
            stored_input["_memory_at"] = str(time.time_ns())
            if trace_response.route == "conversation":
                model = trace_response.model_used
                stored_input["_memory_kind"] = {
                    chat_history.MEMORY_RESET: "reset", chat_history.MEMORY_FORGET: "forget",
                    chat_history.MEMORY_NOTE: "note",
                }.get(model, "skip" if model in chat_history.MEMORY_CONTROLS else "chat")
                if any(step.node == "recall" for step in trace_response.graph_trace):
                    stored_input["_recalled"] = True
            elif trace_response.route not in {"execution_history", "knowledge_rag", "joint", "permission_denied"}:
                stored_input["_memory_kind"] = "topic"
    if scenario in {"inventory_health", "sales_anomaly", "ad_diagnosis", "supplier_evaluation", "logistics_eta_risk", "profit_attribution"} and len(response_json.encode()) > 65_535:
        # Keep the live response intact. Audit summaries fit MySQL TEXT even for many windows.
        digest = sha256(response_json.encode()).hexdigest()
        compact = trace_response.model_copy(update={
            "ad_analysis": None, "supplier_analysis": None, "logistics_analysis": None, "profit_analysis": None, "summary": summary[:2000], "evidence": [], "findings": [],
            "claims": [], "recommendations": [], "evidence_checks": [], "missing_items": [],
            "limitations": [f"大报告仅存审计摘要，完整响应 SHA-256 {digest}",
                            f"证据 {len(response.evidence)} 条，建议 {len(response.recommendations)} 项"],
        })
        response_json = compact.model_dump_json()
        summary = compact.summary
    # model_used may include a localized reason. Keep the response intact and
    # use a bounded identifier for the audit index, including on MySQL.
    model_name = response.model_used
    limit = AIAnalysis.__table__.c.model_name.type.length
    if len(model_name) > limit:
        if model_name.startswith("deterministic-fallback ("):
            model_name = "deterministic-fallback"
        else:
            suffix = "#" + sha256(model_name.encode()).hexdigest()[:12]
            model_name = model_name[:limit - len(suffix)] + suffix
    record = AIAnalysis(
        id=f"aia-{uuid.uuid4().hex[:10]}",
        trace_id=trace_id,
        user_id=user.user_id,
        scenario=scenario,
        input_json=json.dumps(stored_input, ensure_ascii=False, default=str),
        summary=summary,
        response_json=response_json,
        model_name=model_name,
        prompt_version={"product_enrichment": "product-v2", "profit_attribution": "profit-v3", "sales_anomaly": "sales-v2",
                        "ad_diagnosis": "ad-opt-v3", "return_insights": "returns-v2",
                        "supplier_evaluation": "supplier-eval-v2",
                        "logistics_eta_risk": "logistics-eta-v2"}.get(scenario, "v1.3"),
        latency_ms=latency_ms,
        status="success" if response.success else "denied_or_failed",
    )
    db.add(record)
    if not response.success and response.model_used == "rbac-policy-guard":
        write_audit_log(db, user_id=user.user_id, action="ai.permission_denied", result="denied",
                        resource_type="ai_scenario", resource_id=scenario, trace_id=trace_id,
                        detail=response.summary)
    db.commit()
    if (scenario == chat_history.CHAT_SCENARIO and stored_input.get("session_id")
            and trace_response.route == "conversation" and trace_response.follow_up_questions
            and any(step.node == "offer" for step in trace_response.graph_trace)):
        save_offer(user.user_id, user.role, stored_input["session_id"], trace_id)
    return trace_id


@router.get('/usage')
def usage(day: str = '', agent: str = '', model: str = '', trace: str = '', user=Depends(get_current_user)):
    if user.role != 'admin' or not user.explicit_identity:
        raise HTTPException(403, '仅管理员可查看用量')
    return {'channel': settings.channel_status, 'items': meter.report(day, agent, model, trace)}


@router.get("/registry")
def get_ai_registry(_user: UserContext = Depends(get_current_user)):
    chunk_count = hybrid_rag.ensure_indexed()
    if _user.explicit_identity:
        chunk_count += sum(current(d)["chunks"] for d in catalog().values()
                           if not d["archived"] and visible(d, _user))
    return {
        "demo": True,
        "qwen_enabled": settings.qwen_enabled,
        "llm_model": settings.llm_model if settings.qwen_enabled else "deterministic-fallback",
        "model_status": settings.channel_status,
        "rag_indexed_chunks": chunk_count,
        "rag_backend": hybrid_rag.status(),
        "agents": agent_registry.list_metadata(),
        "tools": tool_registry.list_metadata(),
    }


@router.post("/scenarios/profit_attribution", response_model=AIScenarioResponse)
def run_profit_scenario(body: ProfitInput, db: Session = Depends(get_db),
                        user: UserContext = Depends(get_current_user), accept: Annotated[str, Header()] = ""):
    # Strict validation before the generic scenario schema can coerce or discard fields.
    return run_ai_scenario("profit_attribution", ScenarioRunRequest(**body.model_dump(mode="json")),
                           db=db, user=user, accept=accept)


@router.post("/scenarios/{scenario_key}", response_model=AIScenarioResponse)
def run_ai_scenario(
    scenario_key: str,
    body: ScenarioRunRequest,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
    accept: Annotated[str, Header()] = "",
):
    try:
        agent = agent_registry.get(scenario_key)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    allowed, _remaining = check_rate_limit(user.user_id)
    if not allowed:
        raise HTTPException(status_code=429, detail="AI 请求过于频繁，请稍后再试")

    t0 = time.perf_counter()
    params = body.model_dump(exclude_none=True, exclude={"historical", "accept_overdue"})
    if scenario_key == "listing_optimization":
        if body.extra or body.mode == "create_draft":
            raise HTTPException(422, "Listing 仅接受顶层范围，生成不保存草稿")
    else:
        params.pop("listing_id", None)
        params.pop("asin", None)
        params.pop("msku", None)
        params.pop("version_label", None)
    if scenario_key == "global_copilot":
        if "sales_window_days" not in body.model_fields_set:
            params.pop("sales_window_days", None)
        if "target_cover_days" not in body.model_fields_set:
            params.pop("target_cover_days", None)
    # Keep omission distinct from an explicit 0 so a linked REP can supply its saved transit time.
    if "transit_days" not in body.model_fields_set:
        params.pop("transit_days", None)
    if scenario_key == "profit_attribution":
        try:
            params = parse_profit_request(body.model_dump(exclude_unset=True, exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, "利润参数无效，请核对范围、天数、日期及附加字段") from exc
    if (body.historical or body.accept_overdue) and scenario_key != "smart_replenishment":
        raise HTTPException(400, "决策日期与逾期确认仅适用于智能补货")
    if body.adoption is not None and (scenario_key != "smart_replenishment" or body.mode != "create_draft"):
        raise HTTPException(400, "仅确认拟单时可提交所选方案")
    if body.strategy is not None and (scenario_key != "smart_replenishment" or body.mode == "create_draft"):
        raise HTTPException(400, "预测与成本参数仅供补货诊断试算")
    if scenario_key == "smart_replenishment":
        if len(body.question or "") > 240:
            raise HTTPException(400, "补货核查问题限 240 字")
        if body.extra:
            raise HTTPException(400, "补货参数必须在请求顶层明确提交")
        params = body.model_dump(exclude_none=True, exclude_unset=True, exclude={"extra"})
    if scenario_key == "return_insights":
        params = body.model_dump(exclude_unset=True, exclude_none=True)
        if set(params.get("extra", {})) - {"days", "as_of", "source", "mode"}:
            raise HTTPException(422, "请在顶层指定售后店铺和 SKU，附加字段仅支持日期、天数、来源和分析方式")
    if scenario_key in {"sales_anomaly", "ad_diagnosis"}:
        params = body.model_dump(exclude_none=True, exclude_unset=True)
        allowed_extra = {"as_of"}
        if scenario_key == "ad_diagnosis":
            allowed_extra.update({"ad_type", "currency", "campaign_id", "attribution_window", "analysis_mode", "days"})
        if set(body.extra) - allowed_extra:
            raise HTTPException(422, "请在顶层指定店铺、SKU 和窗口，不可通过附加字段覆盖查询范围")
        if "days" in body.extra and "sales_window_days" in params and body.extra["days"] != body.sales_window_days:
            raise HTTPException(422, "广告分析的统计天数不一致")
    if scenario_key == "morning_brief":
        params = body.model_dump(exclude_unset=True, exclude_none=True)
        if set(body.extra) - {"as_of"} or set(params) - {"store_id", "sku_code", "sales_window_days", "extra", "question"}:
            raise HTTPException(422, "晨报仅支持店铺、内部 SKU、天数、问题和 extra.as_of")
    supplier_fields = {
        "supplier_id", "from_replenishment", "required_qty", "required_delivery_date", "required_days",
        "target_stage", "currency", "budget", "freight_per_unit", "period_days", "as_of", "analysis_mode",
    }
    if scenario_key != "supplier_evaluation" and (supplier_fields & body.model_fields_set):
        raise HTTPException(400, "供应商比选与履约周期参数仅适用于供应商评估场景")
    if scenario_key == "supplier_evaluation":
        try:
            raw_supplier = body.model_dump(exclude_none=True, exclude_unset=True)
            parse_supplier_request(raw_supplier)
            params = raw_supplier
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, f"供应商评估参数无效：{exc}") from exc
    if scenario_key == 'inventory_health':
        if (set(body.extra) - {'site', 'risk'} or body.mode == 'create_draft'
                or body.extra.get('site', '') not in ('', 'US', 'UK', 'CN')
                or body.extra.get('risk', '') not in ('', '缺货风险', '高库龄', '待检', '次品隔离', '正常', '暂无现存')):
            raise HTTPException(422, '库存仅接受站点和风险附加筛选，不可覆盖授权范围')
        params = body.model_dump(exclude_none=True, include={'sku_code', 'warehouse_id', 'store_id', 'sales_window_days', 'extra'})
    if scenario_key == "product_enrichment":
        params = body.model_dump(exclude_none=True, exclude_unset=True)
        if set(params) - {"sku_code", "store_id", "warehouse_id", "extra", "question", "sales_window_days", "target_cover_days", "transit_days"}:
            raise HTTPException(422, "商品核查仅接受内部 SKU、店铺及规格资料")
    if scenario_key == "logistics_eta_risk":
        try:
            validate_logistics_extra(body.extra)
            raw_logistics = body.model_dump(exclude_none=True, exclude_unset=True)
            parse_logistics_request(raw_logistics)
            params = raw_logistics
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, f"物流风险分析参数无效：{exc}") from exc
    if "extra" in params and scenario_key not in {"supplier_evaluation", "product_enrichment", "logistics_eta_risk"}:
        extra = params.pop("extra")
        if scenario_key == "global_copilot" and extra.keys() & {
            "sku_code", "warehouse_id", "store_id", "session_id", "question", "user", "user_id", "role",
            "sales_window_days", "currency", "attribution_window", "as_of", "query_mode"
        }:
            raise HTTPException(400, "请直接在请求中指定 Copilot 的问题和查询范围")
        params.update(extra)

    try:
        if params.get("store_id"):
            user.require_store_access(params["store_id"])
        if params.get("warehouse_id"):
            user.require_warehouse_access(params["warehouse_id"])
        if params.get("receiving_warehouse_id"):
            user.require_warehouse_access(params["receiving_warehouse_id"])
        if scenario_key == "ad_diagnosis":
            user.require_module_access("ads")
        if scenario_key == "logistics_eta_risk":
            user.require_module_access("logistics")
        if scenario_key != "global_copilot":
            if not user.can_view_cost and scenario_key in {"smart_replenishment", "profit_attribution", "morning_brief", "supplier_evaluation"}:
                raise PermissionError("无成本查看权")
            if not user.can_view_money and scenario_key not in {"inventory_health", "logistics_eta_risk", "return_insights"}:
                raise PermissionError("当前岗位无金额查看权")
            code = params.get("sku_code")
            if scenario_key == "profit_attribution":
                validate_question(user, params)
                # No open request transaction while waiting on the model.
                db.rollback()
            elif code and scenario_key != "product_enrichment" and not sku_in_scope(db, user, code):
                raise PermissionError("该 SKU 不在授权店铺范围")
        if scenario_key in {"return_insights", "logistics_eta_risk"}:
            db.rollback()  # The investigation uses short-lived read sessions during inference.
        if not settings.local_demo:
            user.require_scenario(scenario_key)
        if scenario_key == "morning_brief":
            db.rollback()
    except PermissionError as exc:
        _deny_scenario(db, user, scenario_key, exc)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def run():
        return _execute_scenario(agent, db, user, scenario_key, params, t0)

    if accept == streaming.MEDIA_TYPE:
        return streaming.AnswerStream(run)
    return run()


def _deny_scenario(db, user, scenario_key, exc):
    db.rollback()
    write_audit_log(db, user_id=user.user_id, action="ai.permission_denied", result="denied",
                    resource_type="ai_scenario", resource_id=scenario_key, detail=str(exc))
    db.commit()
    raise HTTPException(status_code=403, detail=str(exc)) from exc


def _execute_scenario(agent, db, user, scenario_key, params, t0):
    try:
        request = meter.Request(scenario_key)
        token = meter.active.set(request)
        state = 'failed'
        try:
            resp = agent.handler(db=db, user=user, params=params)
            resp.trace_id = request.trace
            adopted = bool(request.calls > request.failures and (resp.model_used or '').startswith(('qwen:', 'mock:')))
            state = ('budget' if request.blocked else 'failed' if not resp.success else 'ok' if adopted
                     else 'fallback' if request.calls else 'rules')
            resp.model_audit = dict(channel=settings.channel_status, calls=request.calls, failures=request.failures,
                                    adopted=adopted, state=state)
            if scenario_key == chat_history.CHAT_SCENARIO:
                resp.model_audit["steps"] = sorted(request.steps, key=lambda step: step["step"])
        finally:
            meter.active.reset(token)
            request.record(0, '', 0, int((time.perf_counter()-t0)*1000), state)
    except PermissionError as exc:
        _deny_scenario(db, user, scenario_key, exc)
    except PlanConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    latency_ms = int((time.perf_counter() - t0) * 1000)
    if scenario_key == chat_history.CHAT_SCENARIO and resp.model_audit is not None:
        resp.model_audit["elapsed_ms"] = latency_ms
    streaming.preview(resp.summary)
    _record_trace(db, user=user, scenario=scenario_key, input_payload=params, response=resp, latency_ms=latency_ms)
    try:
        emit_trace(
            resp.trace_id,
            scenario=scenario_key,
            user_role=user.role,
            response=resp,
            latency_ms=latency_ms,
        )
    except Exception:
        pass
    return resp


@router.post("/replenishment/v2", response_model=AIScenarioResponse)
def run_replenishment_v2(
    body: ScenarioRunRequest,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
    accept: Annotated[str, Header()] = "",
):
    # Old servers ignore unknown mode fields and would turn diagnosis into a draft.
    return run_ai_scenario("smart_replenishment", body, db, user, accept)


@router.post("/chat", response_model=AIScenarioResponse)
def ai_copilot_chat(
    body: ChatRequest,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
    accept: Annotated[str, Header()] = "",
):
    return run_ai_scenario(
        "global_copilot",
        ScenarioRunRequest(**body.model_dump(exclude_none=True)),
        db=db,
        user=user,
        accept=accept,
    )


@router.post("/copilot/handoff/verify")
def verify_copilot_handoff(body: CopilotHandoffVerifyRequest, db: Session = Depends(get_db),
                            user: UserContext = Depends(get_current_user)):
    try:
        return verify_handoff_plan(db, user, **body.model_dump())
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/copilot/effect-reviews")
def copilot_effect_reviews(sku_code: str | None = None, store_id: str | None = None,
                           limit: int = Query(default=20, ge=1, le=50), db: Session = Depends(get_db),
                           user: UserContext = Depends(get_current_user)):
    try:
        return collect_copilot_effect_reviews(db, user, sku_code=sku_code, store_id=store_id, limit=limit)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _learning_dir():
    return getattr(settings, "copilot_learning_dir", BASE_DIR / "data" / "learning")


def _learning_user(user: UserContext = Depends(get_current_user)) -> UserContext:
    # Local demo's implicit administrator is not an authenticated reviewer or submitter.
    if not user.explicit_identity:
        raise HTTPException(401, "请先登录")
    return user


def _learning_reviewer(user: UserContext = Depends(_learning_user)) -> UserContext:
    try:
        user.require_roles(["admin", "approver"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return user


@router.post("/learning/feedback")
def submit_copilot_feedback(body: CopilotFeedbackRequest, user: UserContext = Depends(_learning_user)):
    try:
        item = feedback_store.submit_feedback(_learning_dir(), user, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"feedback": item, "message": "已提交脱敏纠错线索，待人工复核后进入离线训练队列"}


@router.get("/learning/feedback")
def list_copilot_feedback(
    status: str | None = None, limit: int = Query(default=50, ge=1, le=200),
    _user: UserContext = Depends(_learning_reviewer),
):
    base_dir = _learning_dir()
    try:
        items = feedback_store.list_feedback(base_dir, status=status, limit=limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"counts": feedback_store.feedback_counts(base_dir), "items": items}


@router.post("/learning/feedback/{feedback_id}/review")
def review_copilot_feedback(
    feedback_id: str, body: CopilotFeedbackReviewRequest, user: UserContext = Depends(_learning_reviewer),
):
    try:
        item = feedback_store.review_feedback(_learning_dir(), user, feedback_id, **body.model_dump())
    except KeyError as exc:
        raise HTTPException(404, "纠错线索不存在") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"feedback": item}


@router.get("/learning/status")
def copilot_learning_status(_user: UserContext = Depends(_learning_reviewer)):
    try:
        from app.ai.learning.shadow_router import summarize_shadow_status

        shadow = summarize_shadow_status() or {}
    except Exception:
        shadow = {}
    return {
        "feedback_counts": feedback_store.feedback_counts(_learning_dir()),
        "shadow": shadow,
        "auto_training_disabled": True,
    }


@router.delete("/chat/session/{session_id}")
def clear_copilot_session(
    session_id: str,
    user: UserContext = Depends(get_current_user),
):
    clear_session_history(user.user_id, user.role, session_id)
    return {"demo": True, "cleared": True, "session_id": session_id}


@router.get("/chat/sessions")
def list_copilot_sessions(
    limit: int = Query(default=30, ge=1, le=50),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    return {"demo": True, "items": chat_history.list_sessions(db, user, limit)}


@router.get("/chat/sessions/{session_id}")
def get_copilot_session(
    session_id: str,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    detail = chat_history.get_session(db, user, session_id)
    if detail is None:
        raise HTTPException(404, "历史对话不存在或当前岗位不可见")
    return {"demo": True, **detail}


@router.get("/knowledge/search")
def search_knowledge(
    q: str = Query(min_length=1, max_length=1000),
    top_k: int = Query(default=4, ge=1, le=10),
    _user: UserContext = Depends(get_current_user),
):
    try:
        result = reads.call(lambda: search_library(q, _user, top_k))
    except TimeoutError as exc:
        raise HTTPException(504, "知识检索超时，请稍后重试") from exc
    except ConnectionError as exc:
        raise HTTPException(503, "知识检索繁忙，请稍后重试") from exc
    return {"demo": True, "query": q, **result}


def _draft_visible(db, user, draft):
    if draft.action_type == "listing_revision":
        return False  # Only the catalog review route can execute these drafts.
    payload = json.loads(draft.payload_json)
    if draft.action_type.startswith("ad_") and not (
        user.can_view_money and user.can_access_module("ads") and payload.get("store_id")
    ):
        return False
    if draft.action_type == "create_purchase_order":
        if not user.can_view_cost or (payload.get("scope") and not replenishment.accessible(user, payload["scope"])):
            return False
    return ((not payload.get("warehouse_id") or user.can_access_warehouse(payload["warehouse_id"]))
            and (not payload.get("store_id") or user.can_access_store(payload["store_id"]))
            and (not payload.get("sku_code") or sku_in_scope(db, user, payload["sku_code"])))


@router.get("/drafts")
def list_ai_drafts(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _user: UserContext = Depends(get_current_user),
):
    stmt = select(AIActionDraft).order_by(desc(AIActionDraft.created_at))
    if status:
        stmt = stmt.where(AIActionDraft.status == status)
    rows = db.execute(stmt).scalars().all()
    return {
        "demo": True,
        "items": [
            {
                "id": d.id,
                "action_type": d.action_type,
                "title": d.title,
                "status": d.status,
                "request_key": d.request_key,
                "graph_thread_id": d.graph_thread_id,
                "payload": json.loads(d.payload_json),
                "evidence": json.loads(d.evidence_json),
                "created_by": d.created_by,
                "approved_by": d.approved_by,
                "executed_ref_id": d.executed_ref_id,
                "expires_at": d.expires_at.isoformat(),
                "created_at": d.created_at.isoformat(),
            }
            for d in rows if _draft_visible(db, _user, d)
        ],
    }


def _draft_approver(user: UserContext = Depends(get_current_user)) -> UserContext:
    # Check permission before validating the submitted decision, including revoked roles.
    try:
        user.require_roles(["admin", "buyer", "approver"])
        user.require_action("purchase" if user.role == "buyer" else "final")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return user


@router.get("/drafts/{draft_id}/replenishment-review")
def review_replenishment(draft_id: str, db: Session = Depends(get_db),
                         user: UserContext = Depends(_draft_approver)):
    draft = db.get(AIActionDraft, draft_id)
    if not draft or draft.action_type != "create_purchase_order":
        raise HTTPException(404, "采购草稿不存在")
    if not _draft_visible(db, user, draft):
        raise HTTPException(403, "无权复核此草稿")
    original = json.loads(draft.payload_json)
    if draft.status != "pending_approval" or draft.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        raise HTTPException(409, "草稿已处理或已过期")
    if original.get("formula_version") != replenishment.VERSION:
        raise HTTPException(409, "旧版草稿缺少可复算的快照，请驳回后重新诊断")
    try:
        current = replenishment.prepare(db, user, original["inputs"], original["scope"])
        adoption.restore(db, user, current, original)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"demo": True, "changed": current["plan_hash"] != original["plan_hash"],
            "recommended_qty": current["recommended_qty"], "estimated_amount": current["estimated_amount"],
            "currency": current["currency"], "blocks": current["blocks"], "formula": current["formula"]}


@router.post("/drafts/{draft_id}/approve")
def approve_or_reject_draft(
    draft_id: str,
    body: DraftDecisionRequest,
    db: Session = Depends(get_db),
    user: UserContext = Depends(_draft_approver),
):
    """
    人工审批 AI 草稿：
    1. 校验审批角色（admin / approver 终审，兼容 buyer 审批采购草稿）
    2. 校验草稿状态与有效期，防止重复执行
    3. 对补货计划加锁复算，按审批结果创建 PO 或执行广告调整，并写审计日志
    4. 业务事务提交后尝试恢复 LangGraph，图状态不触发重复执行
    """
    draft = db.get(AIActionDraft, draft_id)
    if not draft:
        raise HTTPException(status_code=404, detail=f"草稿不存在: {draft_id}")
    if (user.role == "buyer" and draft.action_type != "create_purchase_order") or not _draft_visible(db, user, draft):
        raise HTTPException(403, "无权审批此草稿")
    if draft.status != "pending_approval":
        raise HTTPException(status_code=400, detail=f"草稿当前状态为 {draft.status}，不可重复审批")

    now = datetime.now(timezone.utc)
    exp = draft.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    original = json.loads(draft.payload_json)
    payload = original.copy()
    decision = "expired" if exp < now else ("executed" if body.approved else "rejected")
    try:
        if draft.action_type == "create_purchase_order" and decision == "executed":
            payload.update(body.model_dump(include={"ordered_qty", "supplier_id", "warehouse_id", "unit_cost"},
                                           exclude_none=True))
        if draft.action_type == "create_purchase_order" or payload.get("warehouse_id"):
            user.require_warehouse_access(payload.get("warehouse_id", "wh-sz-cn"))
        if payload.get("store_id"):
            user.require_store_access(payload["store_id"])
        if draft.action_type == "create_purchase_order":
            lock_skus(db, [original.get("sku_id")])
            if draft.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
                decision = "expired"
        rec_id = original.get("source_recommendation_id")
        rec = require_recommendation_access(db, user, rec_id, for_update=True) if rec_id else None
        if rec and (rec.status != "draft_created" or rec.linked_draft_id != draft.id or rec.linked_po_id):
            if decision == "executed":
                raise ValueError("补货建议与当前待审批草稿状态不一致，请驳回旧草稿")
            # A legacy orphan may be rejected/expired but must not reopen someone else's order.
            rec = None
        if draft.action_type == "create_purchase_order" and decision == "executed":
            replenishment.revalidate(db, user, original, payload, body.note)
    except PlanConflict as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 条件更新与业务写入共用同一事务，避免两人同时决策时重复执行。
    claimed = db.execute(
        update(AIActionDraft)
        .where(AIActionDraft.id == draft.id, AIActionDraft.status == "pending_approval")
        .values(status=decision)
    )
    if claimed.rowcount != 1:
        raise HTTPException(400, "草稿已处理，不可重复审批")
    db.execute(
        update(HandoffTodo)
        .where(HandoffTodo.ref_type == "ai_action_draft", HandoffTodo.ref_id == draft.id,
               HandoffTodo.status == "open")
        .values(status="done", is_read=True, resolved_at=utcnow())
    )
    if decision in ("expired", "rejected") and draft.action_type == "create_purchase_order":
        adoption.withdraw(db, user, original)
    if decision == "expired":
        if rec:
            rec.status, rec.linked_draft_id = "open", None
        db.commit()
        raise HTTPException(status_code=400, detail="草稿已过期，请重新生成")

    graph_resume = None

    if not body.approved:
        draft.status = "rejected"
        draft.approved_by = user.user_id
        if rec and rec.status == "draft_created":
            rec.status, rec.linked_draft_id = "open", None
        write_audit_log(
            db,
            user_id=user.user_id,
            action="ai.draft_reject",
            resource_type="ai_action_draft",
            resource_id=draft.id,
            detail=body.note or "人工驳回草稿",
        )
        db.commit()
        if draft.graph_thread_id:
            graph_resume = resume_replenishment_graph(draft.graph_thread_id, approved=False,
                approver_id=user.user_id, note=body.note, original_values=original, adjusted_values=payload)
        return {
            "demo": True,
            "draft_id": draft.id,
            "status": draft.status,
            "graph_resume": graph_resume,
            "message": "已驳回草稿，未执行任何业务写入",
        }

    # Execute deterministic business action for approved draft
    executed_ref_id = None
    executed_po_id = None
    if draft.action_type == "create_purchase_order":
        try:
            cost = validate_unit_cost(payload.get("unit_cost"))
            payload["unit_cost"] = float(cost)
            payload["estimated_amount"] = float(cost * payload["ordered_qty"])
            po = create_purchase_order(
                db, user=user, supplier_id=payload["supplier_id"],
                warehouse_id=payload.get("warehouse_id", "wh-sz-cn"), sku_id=payload["sku_id"],
                ordered_qty=int(payload["ordered_qty"]), unit_cost=cost,
                currency=payload.get("currency", "USD"), status="approved", source_draft_id=draft.id,
                source_recommendation_id=payload.get("source_recommendation_id"), **adoption.purchase_terms(original, body.note))
        except PermissionError as exc:
            db.rollback()
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PlanConflict as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        executed_ref_id = po.po_no
        executed_po_id = po.id
    elif draft.action_type == "ad_budget_update":
        camp = db.get(AdCampaign, payload.get("campaign_id"))
        if not camp:
            raise HTTPException(status_code=404, detail="广告活动不存在")
        if camp.store_id != payload["store_id"] or camp.currency != payload["currency"]:
            raise HTTPException(409, "广告活动的店铺或币种已变更")
        new_budget = Decimal(str(payload["new_budget"])).quantize(Decimal("0.01"))
        if new_budget <= 0:
            raise HTTPException(status_code=400, detail="广告日预算必须大于 0")
        changed = db.execute(
            update(AdCampaign)
            .where(AdCampaign.id == camp.id, AdCampaign.daily_budget == Decimal(str(payload["old_budget"])))
            .values(daily_budget=new_budget)
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "广告预算已变更，请驳回旧草稿并重新提交")
        executed_ref_id = camp.id
    elif draft.action_type == "ad_negative_keywords":
        kw_ids = set(payload.get("keyword_ids") or [])
        kws = db.scalars(select(AdKeywordFact).where(AdKeywordFact.id.in_(kw_ids))
                         .order_by(AdKeywordFact.id).with_for_update()).all()
        if not kws or len(kws) != len(kw_ids):
            raise HTTPException(status_code=404, detail="关键词记录不存在")
        if any(k.status != "enabled" for k in kws):
            raise HTTPException(409, "关键词已否词或已停用，请驳回旧草稿后重新选择")
        if any(k.store_id != payload["store_id"] or k.clicks < 10 or k.term_type != "search_term" for k in kws):
            raise HTTPException(409, "关键词店铺、类型或样本量已变更，请重新提交")
        for kw in kws:
            kw.status = "negated"
        executed_ref_id = f"negated:{len(kws)}"
    elif draft.action_type == "ad_dayparting_bind":
        camp = db.get(AdCampaign, payload.get("campaign_id"))
        policy = db.get(AdDaypartingPolicy, payload.get("policy_id"))
        if not camp or not policy:
            raise HTTPException(status_code=404, detail="广告活动或分时策略不存在")
        store = db.get(Store, payload["store_id"])
        if not store or policy.status != "enabled" or (
            camp.store_id, policy.marketplace, policy.currency
        ) != (store.id, store.marketplace, store.currency):
            raise HTTPException(409, "分时策略与店铺不匹配或已停用")
        camp.dayparting_policy_id = policy.id
        executed_ref_id = f"{camp.id}:{policy.id}"
    else:
        raise HTTPException(400, "不支持的草稿操作")

    draft.status = "executed"
    draft.approved_by = user.user_id
    draft.executed_ref_id = executed_ref_id
    write_audit_log(
        db,
        user_id=user.user_id,
        action="ai.draft_approve_and_execute",
        resource_type="ai_action_draft",
        resource_id=draft.id,
        detail=json.dumps({"executed_ref": executed_ref_id, "note": body.note,
                           "original_values": original, "adjusted_values": payload}, ensure_ascii=False),
    )
    db.commit()
    if draft.graph_thread_id:
        graph_resume = resume_replenishment_graph(draft.graph_thread_id, approved=True,
            approver_id=user.user_id, note=body.note, original_values=original, adjusted_values=payload)
    msg = (
        (f"审批通过，已生成正式采购单 {executed_ref_id}。" +
         ("审批流程已恢复。" if graph_resume and graph_resume.get("resumed") else "流程记录未恢复，请以采购单为准。"))
        if draft.action_type == "create_purchase_order"
        else f"审批通过！已执行 {draft.title}（{executed_ref_id or draft.id}）"
    )
    return {
        "demo": True,
        "draft_id": draft.id,
        "status": draft.status,
        "executed_ref_id": executed_ref_id,
        "executed_po_id": executed_po_id,
        "graph_resume": graph_resume,
        "message": msg,
    }


@router.get("/traces")
def list_ai_traces(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _user: UserContext = Depends(get_current_user),
):
    filters = () if _user.role == "admin" else (AIAnalysis.user_id == _user.user_id,)
    rows = chat_history.recent_rows(db, limit, *filters)
    return {
        "demo": True,
        "items": [
            {
                "id": r.id,
                "trace_id": r.trace_id,
                "user_id": r.user_id,
                "scenario": r.scenario,
                "summary": ("商品核查 · 请按当前权限重新查询" if r.scenario == "product_enrichment"
                            else "经营晨报 · 请按当前权限重新查询" if r.scenario == "morning_brief"
                            else "利润分析 · 请按当前权限重新查询" if r.scenario == "profit_attribution"
                            else "售后分析 · 请按当前权限重新查询" if r.scenario == "return_insights"
                            else "广告分析 · 请按当前权限重新查询" if r.scenario == "ad_diagnosis"
                            else "销售分析 · 请按当前权限重新查询" if r.scenario == "sales_anomaly"
                            else "供应商评估 · 请按当前权限重新查询" if r.scenario == "supplier_evaluation"
                            else "库存健康 · 请按当前权限重新查询" if r.scenario == "inventory_health"
                            else "物流风险分析 · 请按当前权限重新查询" if r.scenario == "logistics_eta_risk"
                            else chat_history.trace_summary(r, _user)),
                "model_name": r.model_name,
                "prompt_version": r.prompt_version,
                "latency_ms": r.latency_ms,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
    }
