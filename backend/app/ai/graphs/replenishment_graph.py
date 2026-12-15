from __future__ import annotations

"""
【核心 LangGraph #3】Agent 12 智能补货与采购决策（LangGraph Human-in-the-Loop interrupt() + InMemorySaver + Command(resume=...)）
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
from app.core.audit import write_audit_log
from app.domains.procurement.service import (
    compute_replenishment_plan, require_purchasable_sku, require_recommendation_access,
)
from app.models.entities import AIActionDraft, SKU


class ReplenishmentHITLState(TypedDict, total=False):
    plan: dict[str, Any]
    summary: str
    model_used: str
    decision: str  # pending | approved | rejected
    approver_id: str | None
    decision_note: str | None
    original_values: dict
    adjusted_values: dict


def _explain_replenishment(state: ReplenishmentHITLState) -> dict[str, Any]:
    plan = state["plan"]
    supply_note = (f"海外可售库存 {plan['overseas_available']} 件，预计可售 {plan['overseas_cover_days']} 天，"
                   f"海外预计断货日 {plan['overseas_stockout_date'] or '暂无'}；国内中转仓现货 {plan['domestic_available']} 件。"
                   if plan["has_overseas_scope"] else
                   f"本次仅按国内中转仓范围试算，可用 {plan['domestic_available']} 件，未包含海外可售库存。")
    cycle_note = f"总提前期 {plan['total_lead_time_days']} 天 = 工厂交期 {plan['lead_time_days']} 天 + 头程物流 {plan['transit_days']} 天。"
    transfer_note = "国内中转仓现有现货，建议同步安排头程发货至海外仓（库存与物流模块）。" if plan["transfer_alert"] else ""
    gap_note = plan.get("stockout_gap_note") or ""
    slow_note = plan.get("slow_moving_note") or ""
    fallback = (
        f"【演示数据 · 智能补货建议】{plan['sku_code']}（{plan['sku_title']}）当前总可用库存 {plan['total_available']} 件，"
        f"近 {plan['sales_window_days']} 天日均销量 {plan['daily_sales']} 件。{supply_note}{cycle_note}{transfer_note}{gap_note}{slow_note}\n"
        f"按确定性公式计算：{plan['formula']}。\n"
        f"建议向 {plan['supplier_name']} 采购 {plan['recommended_qty']} 件（预估金额 {plan['estimated_amount']} {plan['currency']}），"
        f"已生成待审批采购草稿，请人工审核后再下达采购单。"
    )
    if not plan["recommended_qty"]:
        fallback = (f"【演示数据】{plan['sku_code']} 当前可用库存、有效在途及开放 PO 未收量已覆盖目标需求，"
                    f"建议采购量为 0，无需创建审批草稿。{supply_note}{cycle_note}{transfer_note}{gap_note}{slow_note}{plan['formula']}")
    summary, model_used = invoke_qwen_text(
        "你是跨境电商采购补货经理。严格依据后端确定性公式解释，不得篡改数量、交期或金额。区分海外可售与国内中转库存，断货优先看海外可售天数，总提前期=工厂交期+头程物流天数；transfer_alert 为真时提示同步安排头程发货，交由库存与物流模块处理；存在 stockout_gap_days 时明确提示在途晚到导致的断货空窗天数，这是业务风险而非缺失数据；slow_moving_alert 为真时优先建议清仓消化库存，谨慎新增采购，避免长期仓储费；采购仅生成待审批草稿，用业务语言解释。",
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
    return Command(goto=target, update={"approver_id": approver_id, "decision_note": note,
        "original_values": human_payload.get("original_values", {}) if isinstance(human_payload, dict) else {},
        "adjusted_values": human_payload.get("adjusted_values", {}) if isinstance(human_payload, dict) else {}})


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


def resume_replenishment_graph(thread_id: str, *, approved: bool, approver_id: str, note: str = "",
        original_values: dict | None = None, adjusted_values: dict | None = None) -> dict[str, Any]:
    """Resume a paused LangGraph HITL replenishment thread via Command(resume=...)."""
    config = {"configurable": {"thread_id": thread_id}}
    try:
        resumed = replenishment_hitl_graph.invoke(
            Command(resume={"approved": approved, "approver_id": approver_id, "note": note,
                            "original_values": original_values or {}, "adjusted_values": adjusted_values or {}}),
            config=config,
        )
        return {"resumed": True, "decision": resumed.get("decision", "approved" if approved else "rejected"),
                "original_values": resumed.get("original_values", {}), "adjusted_values": resumed.get("adjusted_values", {})}
    except Exception:
        # In case server restarted and InMemorySaver cleared thread state, DB draft remains authoritative
        return {"resumed": False, "decision": "approved" if approved else "rejected"}


@agent_registry.register(
    scenario_key="smart_replenishment",
    agent_id="Agent 12",
    name="智能补货与采购决策",
    owner="procurement",
    priority="P0",
    tech_stack=["LangGraph HITL (interrupt/resume)", "Deterministic Formula", "Qwen"],
    description="基于销量、可用库存、有效在途、交期与安全库存计算建议采购量，经 LangGraph interrupt() 挂起生成待审批 PO 草稿",
)
def run_agent_12(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code", "SKU-A100")
    target_cover_days = int(params.get("target_cover_days", 30))
    warehouse_id = params.get("warehouse_id")
    rec = None
    if params.get("recommendation_id"):
        rec = require_recommendation_access(db, user, params["recommendation_id"])
        if rec.status != "open":
            raise ValueError("仅 open 补货建议可生成 AI 草稿")
        if not params.get("sku_code"):
            sku_code = db.get(SKU, rec.sku_id).sku_code
        warehouse_id = warehouse_id or rec.target_warehouse_id
    plan = compute_replenishment_plan(db, sku_code=sku_code, target_cover_days=target_cover_days,
        sales_window_days=int(params.get("sales_window_days", 7)), warehouse_id=warehouse_id, user=user,
        transit_days=params.get("transit_days", rec.transit_days if rec else 0))
    if rec and rec.sku_id != plan["sku_id"]:
        raise ValueError("建议单与 SKU 不匹配")
    if plan["recommended_qty"] > 0:
        user.require_roles(["admin", "buyer", "operator"])
        user.require_warehouse_access(warehouse_id or "wh-sz-cn")
        require_purchasable_sku(db, plan["sku_id"], plan["currency"], lock=False)

    thread_id = f"repl-{sku_code.lower()}-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    result = (replenishment_hitl_graph.invoke({"plan": plan}, config=config)
              if plan["recommended_qty"] else _explain_replenishment({"plan": plan}))

    trace = [
        GraphStepTrace(node="compute_replenishment_plan", summary=f"确定性公式计算建议量={plan['recommended_qty']} 件"),
        GraphStepTrace(node="explain_replenishment", summary=f"生成可复算业务解释 ({result.get('model_used')})"),
    ]
    if plan["recommended_qty"]:
        trace.append(GraphStepTrace(node="human_approval_gate [interrupt]", status="interrupted",
                                    summary=f"LangGraph 已挂起等待人工审批 (thread={thread_id})"))

    draft_ref: DraftRef | None = None
    if plan["recommended_qty"] > 0:
        draft_id = f"drf-{uuid.uuid4().hex[:10]}"
        req_key = f"ai-po-{sku_code.lower()}-{uuid.uuid4().hex[:8]}"
        payload = {
            "sku_id": plan["sku_id"],
            "sku_code": plan["sku_code"],
            "supplier_id": plan["supplier_id"],
            "supplier_name": plan["supplier_name"],
            "warehouse_id": warehouse_id or "wh-sz-cn",
            "ordered_qty": plan["recommended_qty"],
            "unit_cost": plan["unit_cost"],
            "currency": plan["currency"],
            "estimated_amount": plan["estimated_amount"],
            "formula": plan["formula"],
            "transit_days": plan["transit_days"],
            "total_lead_time_days": plan["total_lead_time_days"],
            "source_recommendation_id": rec.id if rec else None,
        }
        evidence_list = [
            {"source_type": "formula", "source_id": "compute_replenishment_plan", "metric": "recommended_qty", "value": plan["recommended_qty"], "unit": "件", "calculation_note": plan["formula"]},
            {"source_type": "domain_tool", "source_id": "inventory_balances", "metric": "total_available", "value": plan["total_available"], "unit": "件", "calculation_note": f"cover_days={plan['cover_days']}"},
            {"source_type": "domain_tool", "source_id": "purchase_orders", "metric": "open_po_qty", "value": plan["open_po_qty"], "unit": "件"},
            {"source_type": "domain_tool", "source_id": "sales_orders", "metric": "sales_window_days", "value": plan["sales_window_days"], "unit": "天"},
        ]
        evidence_list.extend({"source_type": "domain_tool", "source_id": "replenishment_calculator", "metric": metric,
                              "value": plan[metric], "unit": unit}
            for metric, unit in (("overseas_available", "件"), ("domestic_available", "件"),
                                 ("overseas_cover_days", "天"), ("transit_days", "天"), ("total_lead_time_days", "天")))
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
        if rec:
            # Recheck after the model call so a manual conversion cannot lose its link.
            rec = require_recommendation_access(db, user, rec.id, for_update=True)
            if rec.status != "open" or rec.linked_draft_id or rec.linked_po_id:
                raise ValueError("补货建议已被处理，请刷新后重新选择")
            rec.status, rec.linked_draft_id = "draft_created", draft.id
        require_purchasable_sku(db, plan["sku_id"], plan["currency"])
        db.add(draft)
        write_audit_log(db, user_id=user.user_id, action="procurement.ai_draft_created",
            resource_type="ai_action_draft", resource_id=draft.id,
            detail=json.dumps({"source_recommendation_id": rec.id if rec else None, "payload": payload}, ensure_ascii=False))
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
        EvidenceItem(source_type="domain_tool", source_id="sales_orders", metric="daily_sales_7d", value=plan["daily_sales"], unit="件/天", time_range=f"截至 {plan['data_as_of']}", calculation_note=f"{plan['sales_window_days']}天总销量={plan['sales_window_qty']}，实际样本{plan['actual_sample_days']}天"),
        EvidenceItem(source_type="domain_tool", source_id="purchase_orders", metric="open_po_qty", value=plan["open_po_qty"], unit="件"),
        EvidenceItem(source_type="domain_tool", source_id="sales_orders", metric="sales_window_days", value=plan["sales_window_days"], unit="天"),
        EvidenceItem(source_type="domain_tool", source_id="suppliers", metric="lead_time_days", value=plan["lead_time_days"], unit="天", calculation_note=plan["supplier_name"]),
    ]
    evidence.extend(EvidenceItem(source_type="domain_tool", source_id="replenishment_calculator",
        metric=metric, value=plan[metric] if plan[metric] is not None else "本次未包含海外仓", unit=unit)
        for metric, unit in (("overseas_available", "件"), ("domestic_available", "件"),
                             ("overseas_cover_days", "天"), ("transit_days", "天"), ("total_lead_time_days", "天")))
    scope_days = plan["overseas_cover_days"] if plan["has_overseas_scope"] else plan["cover_days"]
    findings = [FindingItem(
        title=f"{plan['sku_code']} 补货风险等级：{plan['risk_level'].upper()}（{'海外可售' if plan['has_overseas_scope'] else '国内覆盖'} {scope_days} 天 vs 总提前期 {plan['total_lead_time_days']} 天）",
        severity=plan["risk_level"],
        detail=f"海外可售 {plan['overseas_available']} 件；国内中转现货 {plan['domestic_available']} 件；"
               f"总提前期 = 工厂 {plan['lead_time_days']} 天 + 头程 {plan['transit_days']} 天；"
               f"海外预计断货日：{plan['overseas_stockout_date'] or '本次未包含海外仓或暂无预测'}；有效在途 {plan['effective_inbound']} 件。",
        sku_code=plan["sku_code"])]
    recommendations = [RecommendationItem(
        action=f"审批通过草稿 {draft_ref.draft_id} 以生成正式采购单" if draft_ref else "当前采购供给已覆盖目标，暂无需新增采购",
        priority=plan["priority"], rationale=plan["formula"], requires_approval=draft_ref is not None)]
    if plan["transfer_alert"]:
        findings.append(FindingItem(title="国内有现货，建议先发头程", severity="high",
            detail="国内中转仓现有现货，建议同步安排头程发货至海外仓（库存与物流模块），国内库存不等于海外可售。",
            sku_code=plan["sku_code"]))
        recommendations.append(RecommendationItem(action="同步安排国内中转仓头程发货至海外仓（库存与物流模块）",
            priority="P0", rationale=f"国内现货 {plan['domestic_available']} 件，海外仅可售 {plan['overseas_cover_days']} 天，头程需 {plan['transit_days']} 天。",
            requires_approval=True))
    if plan.get("stockout_gap_days"):
        findings.append(FindingItem(title=f"在途晚于断货日，存在约 {plan['stockout_gap_days']} 天断货空窗",
            severity="high", detail=plan["stockout_gap_note"], sku_code=plan["sku_code"]))
        evidence.append(EvidenceItem(source_type="formula", source_id="replenishment_calculator",
            metric="stockout_gap_days", value=plan["stockout_gap_days"], unit="天",
            calculation_note=plan["stockout_gap_note"]))
    if plan.get("slow_moving_alert"):
        findings.append(FindingItem(title=f"高库龄/滞销提醒：最长库龄 {plan['max_inventory_age_days']} 天",
            severity="medium", detail=plan["slow_moving_note"], sku_code=plan["sku_code"]))
        recommendations.append(RecommendationItem(action="优先评估清仓促销、消化现有库存，谨慎新增采购",
            priority="P1", rationale=plan["slow_moving_note"], requires_approval=False))
        evidence.append(EvidenceItem(source_type="domain_tool", source_id="inventory_balances",
            metric="max_inventory_age_days", value=plan["max_inventory_age_days"], unit="天",
            calculation_note="当前权限范围内最大库龄，仅作风险提醒，不自动阻止人工采购"))

    return AIScenarioResponse(
        scenario="smart_replenishment",
        agent_id="Agent 12",
        owner="procurement",
        summary=result.get("summary", ""),
        findings=findings,
        recommendations=recommendations,
        evidence=evidence,
        data_as_of=plan["data_as_of"],
        confidence=0.70 if plan["data_limitations"] else 0.94,
        requires_approval=draft_ref is not None,
        draft_ref=draft_ref,
        limitations=["AI 绝不直接下达采购单，已通过 LangGraph interrupt() 暂停等待人工审批；演示数据不含季节性促销预测"] + plan["data_limitations"],
        graph_trace=trace,
        model_used=result.get("model_used", "deterministic-fallback"),
    )
