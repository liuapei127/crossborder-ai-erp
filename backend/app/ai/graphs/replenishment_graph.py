from __future__ import annotations

"""
【组长核心 LangGraph #3】Agent 12 智能补货与采购决策（LangGraph Human-in-the-Loop interrupt() + InMemorySaver + Command(resume=...)）
图结构：
  START -> explain_replenishment -> human_approval_gate [interrupt()]
                                        ├─ (approved=True)  -> finalize_approved -> END
                                        └─ (approved=False) -> finalize_rejected -> END

亮点：
1. 补货数量 100% 由确定性公式 compute_replenishment_plan 计算，绝不让 LLM 编造数字；
2. 图运行到 human_approval_gate 时调用 LangGraph `interrupt()` 暂停并持久化到 Checkpointer；
3. 业务数据库写入一条 `pending_approval` 的 AIActionDraft 并绑定 `graph_thread_id`；
4. 人类主管在前端点击“批准”后，服务端调用 `Command(resume={"approved": True})` 恢复图执行，并经确定性采购接口生成正式 PO！
"""

from datetime import datetime, timedelta, timezone
import json
from typing import Any, Literal, TypedDict
import uuid

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry
from app.ai.schemas import (
    AIScenarioResponse,
    DraftRef,
    EvidenceItem,
    FindingItem,
    GraphStepTrace,
    RecommendationItem,
)
from app.core.security import UserContext
from app.domains.procurement.service import compute_replenishment_plan
from app.models.entities import AIActionDraft


class ReplenishmentHITLState(TypedDict, total=False):
    plan: dict[str, Any]
    summary: str
    model_used: str
    decision: str  # pending | approved | rejected
    approver_id: str | None
    decision_note: str | None


def _explain_replenishment(state: ReplenishmentHITLState) -> dict[str, Any]:
    plan = state["plan"]
    fallback = (
        f"【演示数据 · 智能补货建议】{plan['sku_code']}（{plan['sku_title']}）当前总可用库存 {plan['total_available']} 件，"
        f"近 7 天日均销量 {plan['daily_sales']} 件，预计仅可覆盖 {plan['cover_days']} 天（交期 {plan['lead_time_days']} 天，"
        f"预计断货日 {plan['estimated_stockout_date'] or '暂无'}）。\n"
        f"按确定性公式计算：{plan['formula']}。\n"
        f"建议向 {plan['supplier_name']} 采购 {plan['recommended_qty']} 件（预估金额 {plan['estimated_amount']} {plan['currency']}），"
        f"已通过 LangGraph HITL 节点挂起并生成待审批 PO 草稿，请人工审核后执行。"
    )
    summary, model_used = invoke_qwen_text(
        "你是跨境电商采购补货经理。严格依据后端确定性公式结果解释补货紧迫性与建议数量，不得篡改任何数量、交期或金额，声明仅生成待审批草稿。",
        f"补货计算结果：{plan}",
        fast=False,
        fallback_text=fallback,
    )
    return {"summary": summary, "model_used": model_used, "decision": "pending"}


def _human_approval_gate(state: ReplenishmentHITLState) -> Command[Literal["finalize_approved", "finalize_rejected"]]:
    plan = state["plan"]
    human_payload = interrupt({
        "question": f"是否批准为 {plan['sku_code']} 创建 {plan['recommended_qty']} 件采购订单草稿？",
        "sku_code": plan["sku_code"],
        "recommended_qty": plan["recommended_qty"],
        "estimated_amount": plan["estimated_amount"],
        "currency": plan["currency"],
        "formula": plan["formula"],
    })
    approved = bool(human_payload.get("approved")) if isinstance(human_payload, dict) else bool(human_payload)
    approver_id = human_payload.get("approver_id") if isinstance(human_payload, dict) else None
    note = human_payload.get("note") if isinstance(human_payload, dict) else None
    target = "finalize_approved" if approved else "finalize_rejected"
    return Command(goto=target, update={"approver_id": approver_id, "decision_note": note})


def _finalize_approved(state: ReplenishmentHITLState) -> dict[str, Any]:
    return {"decision": "approved"}


def _finalize_rejected(state: ReplenishmentHITLState) -> dict[str, Any]:
    return {"decision": "rejected"}


_hitl_checkpointer = InMemorySaver()
_builder = StateGraph(ReplenishmentHITLState)
_builder.add_node("explain_replenishment", _explain_replenishment)
_builder.add_node("human_approval_gate", _human_approval_gate)
_builder.add_node("finalize_approved", _finalize_approved)
_builder.add_node("finalize_rejected", _finalize_rejected)
_builder.add_edge(START, "explain_replenishment")
_builder.add_edge("explain_replenishment", "human_approval_gate")
_builder.add_edge("finalize_approved", END)
_builder.add_edge("finalize_rejected", END)
replenishment_hitl_graph = _builder.compile(checkpointer=_hitl_checkpointer)


def resume_replenishment_graph(thread_id: str, *, approved: bool, approver_id: str, note: str = "") -> dict[str, Any]:
    """Resume a paused LangGraph HITL replenishment thread via Command(resume=...)."""
    config = {"configurable": {"thread_id": thread_id}}
    try:
        resumed = replenishment_hitl_graph.invoke(
            Command(resume={"approved": approved, "approver_id": approver_id, "note": note}),
            config=config,
        )
        return {"resumed": True, "decision": resumed.get("decision", "approved" if approved else "rejected")}
    except Exception:
        # In case server restarted and InMemorySaver cleared thread state, DB draft remains authoritative
        return {"resumed": False, "decision": "approved" if approved else "rejected"}


@agent_registry.register(
    scenario_key="smart_replenishment",
    agent_id="Agent 12",
    name="智能补货与采购决策",
    owner="leader",
    priority="P0",
    tech_stack=["LangGraph HITL (interrupt/resume)", "Deterministic Formula", "Qwen"],
    description="基于销量、可用库存、有效在途、交期与安全库存计算建议采购量，经 LangGraph interrupt() 挂起生成待审批 PO 草稿",
)
def run_agent_12(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code", "SKU-A100")
    target_cover_days = int(params.get("target_cover_days", 30))
    plan = compute_replenishment_plan(db, sku_code=sku_code, target_cover_days=target_cover_days)

    thread_id = f"repl-{sku_code.lower()}-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    result = replenishment_hitl_graph.invoke({"plan": plan}, config=config)

    trace = [
        GraphStepTrace(node="compute_replenishment_plan", summary=f"确定性公式计算建议量={plan['recommended_qty']} 件"),
        GraphStepTrace(node="explain_replenishment", summary=f"生成可复算业务解释 ({result.get('model_used')})"),
        GraphStepTrace(node="human_approval_gate [interrupt]", status="interrupted", summary=f"LangGraph 已挂起等待人工审批 (thread={thread_id})"),
    ]

    draft_ref: DraftRef | None = None
    if plan["recommended_qty"] > 0:
        draft_id = f"drf-{uuid.uuid4().hex[:10]}"
        req_key = f"ai-po-{sku_code.lower()}-{uuid.uuid4().hex[:8]}"
        payload = {
            "sku_id": plan["sku_id"],
            "sku_code": plan["sku_code"],
            "supplier_id": plan["supplier_id"],
            "supplier_name": plan["supplier_name"],
            "warehouse_id": "wh-sz-cn",
            "ordered_qty": plan["recommended_qty"],
            "unit_cost": plan["unit_cost"],
            "currency": plan["currency"],
            "estimated_amount": plan["estimated_amount"],
            "formula": plan["formula"],
        }
        evidence_list = [
            {"source_type": "formula", "source_id": "compute_replenishment_plan", "metric": "recommended_qty", "value": plan["recommended_qty"], "unit": "件", "calculation_note": plan["formula"]},
            {"source_type": "domain_tool", "source_id": "inventory_balances", "metric": "total_available", "value": plan["total_available"], "unit": "件", "calculation_note": f"cover_days={plan['cover_days']}"},
        ]
        draft = AIActionDraft(
            id=draft_id,
            action_type="create_purchase_order",
            title=f"智能补货 PO 草稿：{plan['sku_code']} × {plan['recommended_qty']} 件（{plan['estimated_amount']} {plan['currency']}）",
            payload_json=json.dumps(payload, ensure_ascii=False),
            evidence_json=json.dumps(evidence_list, ensure_ascii=False),
            graph_thread_id=thread_id,
            status="pending_approval",
            request_key=req_key,
            created_by=user.user_id,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
        db.add(draft)
        db.commit()
        draft_ref = DraftRef(
            draft_id=draft.id,
            action_type=draft.action_type,
            status=draft.status,
            title=draft.title,
            request_key=draft.request_key,
            graph_thread_id=thread_id,
            payload=payload,
        )

    evidence = [
        EvidenceItem(source_type="formula", source_id="replenishment_calculator", metric="recommended_qty", value=plan["recommended_qty"], unit="件", calculation_note=plan["formula"]),
        EvidenceItem(source_type="domain_tool", source_id="inventory_balances", metric="total_available", value=plan["total_available"], unit="件", calculation_note=f"on_hand={plan['total_on_hand']}, reserved={plan['total_reserved']}, damaged={plan['total_damaged']}"),
        EvidenceItem(source_type="domain_tool", source_id="sales_orders", metric="daily_sales_7d", value=plan["daily_sales"], unit="件/天", time_range=f"截至 {plan['data_as_of']}", calculation_note=f"7天总销量={plan['sales_7d']}"),
        EvidenceItem(source_type="domain_tool", source_id="suppliers", metric="lead_time_days", value=plan["lead_time_days"], unit="天", calculation_note=plan["supplier_name"]),
    ]

    return AIScenarioResponse(
        scenario="smart_replenishment",
        agent_id="Agent 12",
        owner="leader",
        summary=result.get("summary", ""),
        findings=[
            FindingItem(
                title=f"{plan['sku_code']} 补货风险等级：{plan['risk_level'].upper()}（覆盖 {plan['cover_days']} 天 vs 交期 {plan['lead_time_days']} 天）",
                severity="high" if plan["risk_level"] == "high" else "medium",
                detail=f"预计断货日：{plan['estimated_stockout_date'] or '暂无'}；有效可抵扣在途：{plan['effective_inbound']} 件。",
                sku_code=plan["sku_code"],
            )
        ],
        recommendations=[
            RecommendationItem(
                action=f"审批通过草稿 {draft_ref.draft_id} 以生成正式采购订单 PO" if draft_ref else "当前库存充足，暂无需补货",
                priority="P0" if plan["risk_level"] == "high" else "P2",
                rationale=plan["formula"],
                requires_approval=draft_ref is not None,
            )
        ],
        evidence=evidence,
        data_as_of=plan["data_as_of"],
        confidence=0.94,
        requires_approval=draft_ref is not None,
        draft_ref=draft_ref,
        limitations=["AI 绝不直接下达采购单，已通过 LangGraph interrupt() 暂停等待人工审批；演示数据不含季节性促销预测"],
        graph_trace=trace,
        model_used=result.get("model_used", "deterministic-fallback"),
    )
