from __future__ import annotations

"""Agent 12. Read-only diagnosis precedes an explicit, versioned draft command.
The DB transaction owns purchase execution. The graph tracks the approval conversation.
"""
from datetime import datetime, timedelta, timezone
import json
from typing import Any, Literal, TypedDict
import uuid

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy.orm import Session

from app.ai.graphs.replenishment_investigation import investigate
from app.ai.registry import agent_registry, tool_registry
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
from app.domains.procurement import decision
from app.domains.procurement.adoption import link_transfers
from app.domains.procurement.recovery import snapshot as recovery_snapshot
from app.domains.procurement.projection import compare_supply, overdue_scenarios
from app.domains.procurement.strategy import StrategyOptions, strategy
from app.domains.procurement.service import require_purchasable_sku
from app.models.entities import AIActionDraft


class ReplenishmentHITLState(TypedDict, total=False):
    plan: dict[str, Any]
    summary: str
    model_used: str
    decision: str  # pending | approved | rejected
    approver_id: str | None
    decision_note: str | None
    original_values: dict
    adjusted_values: dict


def _explain_replenishment(plan, *, creating):
    """Render only verified server-side statements."""
    if not plan["demand_scope"]["resolved"]:
        return (f"【演示数据】{plan['sku_code']} · 决策日 {plan['decision_date']}，销量截至 {plan['data_as_of']}。"
                + "；".join(plan["blocks"]) + "。无法确认覆盖、断货日及采购量，未创建草稿。")
    options = {"review": "请核对库存、在途批次和采购交期。"}
    if plan.get("supplier_watch"):
        options["supplier"] = "默认供应商交期较长或准时率偏低，请复核交付承诺。"
    if plan["stockout_gap_days"]:
        options["expedite"] = "先核实最早一批在途能否加急，联系运营评估控量。"
    if plan["slow_moving_alert"]:
        options["clearance"] = "优先核查高库龄批次和清仓计划。"
    if plan["transfer_alert"] and plan["transit_days"] <= plan["overseas_cover_days"]:
        options["transfer"] = "请核实国内仓可调量和发仓时效。"
    default = next((k for k in ("expedite", "clearance", "transfer", "supplier") if k in options), "review")
    notes = [f"【演示数据】{plan['sku_code']} · 截至 {plan['data_as_of']}，"
             f"近 {plan['sales_window_days']} 天日均 {plan['daily_sales']} 件。"]
    notes.append(f"{'历史推演' if plan['historical'] else '决策日'} {plan['decision_date']}。")
    if plan["overdue_qty"]:
        notes.append(f"逾期未收 {plan['overdue_qty']} 件已排除，请先催货并核实重复采购风险。")
    if plan["has_overseas_scope"]:
        cover = f"约可售 {plan['overseas_cover_days']} 天" if plan["daily_sales"] else "暂无销量预测"
        notes.append(f"海外可售 {plan['overseas_available']} 件，{cover}，国内可用 {plan['domestic_available']} 件。")
    else:
        notes.append(f"仅按国内仓可用 {plan['domestic_available']} 件试算，未含海外仓。")
    if plan["stockout_gap_note"]:
        notes.append(plan["stockout_gap_note"])
    if plan["transfer_alert"] and plan["transit_days"] > plan["overseas_cover_days"]:
        notes.append(f"按 {plan['transit_days']} 天头程，普通调拨赶不上首次断货。")
    if plan["slow_moving_note"]:
        notes.append(plan["slow_moving_note"])
    if plan["pending_review_qty"]:
        notes.append(f"销量含 {plan['pending_review_qty']} 件待核订单，请复核。")
    notes.extend([options[default], plan["formula"]])
    if plan["recommended_qty"]:
        notes.append(f"建议采购 {plan['recommended_qty']} 件，预计 {plan['currency']} {plan['estimated_amount']:.2f}。")
    notes.append("仅诊断，未创建草稿。" if not creating else "已生成待审批采购草稿，尚未下单。")
    return "\n\n".join(notes)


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
_builder.add_node("human_approval_gate", _human_approval_gate)
_builder.add_node("finalize_approved", _finalize_approved)
_builder.add_node("finalize_rejected", _finalize_rejected)
_builder.add_edge(START, "human_approval_gate")
_builder.add_edge("finalize_approved", END)
_builder.add_edge("finalize_rejected", END)
replenishment_hitl_graph = _builder.compile(checkpointer=_hitl_checkpointer)


def resume_replenishment_graph(thread_id: str, *, approved: bool, approver_id: str, note: str = "",
        original_values: dict | None = None, adjusted_values: dict | None = None) -> dict[str, Any]:
    """Resume a paused LangGraph HITL replenishment thread via Command(resume=...)."""
    config = {"configurable": {"thread_id": thread_id}}
    try:
        if not replenishment_hitl_graph.get_state(config).next:
            return {"resumed": False, "decision": "approved" if approved else "rejected"}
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
    tech_stack=["LangChain Tools", "LangGraph Investigation + HITL", "RAG", "Deterministic Formula", "Qwen"],
    description="只读诊断供需与断货风险，确认后按计划版本生成待审采购草稿",
)
def run_agent_12(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    creating = params.get("mode", "diagnose") == "create_draft"
    sku, rec, inputs, scope = decision.resolve_inputs(db, user, params)
    sku_code = sku.sku_code
    if creating:
        plan = decision.prepare_creation(db, user, params, sku, rec, inputs, scope)
        if isinstance(plan, AIActionDraft):
            draft = plan
            pending = draft.status == "pending_approval"
            response = AIScenarioResponse(
                scenario="smart_replenishment", agent_id="Agent 12", owner="procurement",
                summary=f"【演示数据】沿用已有草稿 {draft.id}，未重复创建。",
                data_as_of=json.loads(draft.payload_json)["data_as_of"], confidence=1,
                requires_approval=pending, model_used="deterministic-replay",
                draft_ref=DraftRef(draft_id=draft.id, action_type=draft.action_type,
                    status=draft.status, title=draft.title, request_key=draft.request_key,
                    graph_thread_id=draft.graph_thread_id, payload=json.loads(draft.payload_json)))
            db.flush()
            return response
    else:
        if rec and rec.status != "open":
            raise ValueError("补货建议已被处理，请刷新后重新选择")
        require_purchasable_sku(db, sku.id, sku.currency, lock=False)
        plan = decision.prepare(db, user, inputs, scope)
    report, citations, model = None, [], "deterministic"
    projection = None if plan.get("selection") else compare_supply(plan)
    analysis = None
    scorecard = None
    rec_id = rec.id if rec else None
    if not creating:
        analysis = strategy(db, user, sku, plan, projection, StrategyOptions(**params.get("strategy", {})))
        if plan["supplier_id"] and plan["recommended_qty"]:
            scores = tool_registry.invoke("get_supplier_scorecard", db, user, supplier_id=plan["supplier_id"])
            scorecard = next(iter(scores["items"]), None)
            plan["supplier_watch"] = bool(scorecard and scorecard["risk_flag"] == "watch")
        # End the read transaction before waiting on Qwen. No write path calls the model.
        db.rollback()
        report, citations, model = investigate(db, user, plan, (params.get("question") or "").strip())
    summary = _explain_replenishment(plan, creating=creating)
    if analysis and analysis["offers"]:
        top = analysis["offers"][0]
        if len(analysis["offers"]) == 1:
            summary += "\n仅一家有效报价，暂无横向比价。"
        elif top["score"] is not None:
            case = top["cases"][top["best"]]
            summary += (f"\n同币种比价 {len(analysis['offers'])} 家，推荐 {top['name']} V{top['version']}，"
                        f"{case['route']}头程，采购 {case['qty']} 件，综合 {top['score']:.2f} 分。")
    if creating:
        thread_id = f"repl-{uuid.uuid4().hex}"


    trace = [
        GraphStepTrace(node="compute_replenishment_plan", summary=f"确定性公式计算建议量={plan['recommended_qty']} 件"),
    ]
    if scorecard:
        trace.insert(1, GraphStepTrace(node="get_supplier_scorecard",
            summary=f"默认供应商准时率 {scorecard['on_time_rate']:.0%}，交期 {scorecard['lead_time_days']} 天"))
    if projection:
        trace.append(GraphStepTrace(node="compare_supply",
            summary=f"推演 {projection['days']} 天，对比 {len(projection['scenarios'])} 种供给方案"))
    if analysis:
        trace.append(GraphStepTrace(node="forecast_and_allocate",
            summary=f"按 {len(analysis['forecasts'])} 个店铺预测，在 {len(analysis['destinations'])} 个匹配仓分配需求"))
        trace.append(GraphStepTrace(node="compare_costs", summary=f"比较 {len(analysis['cases'])} 个备选方案"))
        trace.append(GraphStepTrace(node="compare_supplier_offers", summary=f"同币种有效供应商报价 {len(analysis['offers'])} 家"))
    if report:
        trace.extend(GraphStepTrace(node=step["tool"], summary=f"第 {step['round']} 轮 · {step['summary']}")
                     for step in report["steps"])
        trace.append(GraphStepTrace(node="investigation_stop", summary=report["reason"]))
        trace.append(GraphStepTrace(node="procurement_sop", summary=f"可引用流程参考 {len(citations)} 条"))
    trace.append(GraphStepTrace(node="explain_replenishment", summary=f"生成可复算业务解释 ({model})"))
    if creating:
        trace.append(GraphStepTrace(node="human_approval_gate [interrupt]", status="interrupted",
                                    summary=f"LangGraph 已挂起等待人工审批 (thread={thread_id})"))

    draft_ref: DraftRef | None = None
    if creating:
        draft_id = f"drf-{uuid.uuid4().hex[:10]}"
        link_transfers(db, user, draft_id, plan)
        if plan.get("selection", {}).get("transfer_plans"):
            summary += " 已关联现货调拨草稿，采购通过后须单独提交调拨审批，尚未锁库。"
        req_key, fingerprint = decision.request_identity(user, params)
        payload = {
            "selection": plan.get("selection"),
            "packing": plan["packing"], "boxes": plan["boxes"],
            "selling_store_ids": plan["selling_store_ids"],
            "forecast_week": plan["forecast_week"],
            "demand_scope": plan["demand_scope"],
            "sku_id": plan["sku_id"],
            "sku_code": plan["sku_code"],
            "supplier_id": plan["supplier_id"],
            "supplier_name": plan["supplier_name"],
            "warehouse_id": params["receiving_warehouse_id"],
            "inputs": inputs, "scope": scope, "plan_hash": plan["plan_hash"],
            "data_as_of": plan["data_as_of"], "formula_version": plan["formula_version"],
            "decision_date": plan["decision_date"], "overdue_qty": plan["overdue_qty"],
            "accept_overdue": bool(params.get("accept_overdue")),
            "replacement_sources": recovery_snapshot(db, plan),
            "supply_events": plan["supply_events"], "moq": plan["moq"],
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
        if plan.get("selection"):
            vendor = plan["selection"]["vendor"]
            evidence_list.append(dict(source_type="domain_tool", source_id=vendor["quote_id"], metric="unit_cost",
                                      value=vendor["unit_cost"], unit=plan["currency"],
                                      calculation_note=f"{vendor['name']} V{vendor['version']}"))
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
            # prepare_creation holds the SKU and linked REP locks until this commit.
            rec.status, rec.linked_draft_id = "draft_created", draft.id
        db.add(draft)
        decision.bind_request(db, user, req_key, fingerprint, draft)
        write_audit_log(db, user_id=user.user_id, action="procurement.ai_draft_created",
            resource_type="ai_action_draft", resource_id=draft.id,
            detail=json.dumps({"source_recommendation_id": rec.id if rec else None, "payload": payload}, ensure_ascii=False))
        db.flush()
        replenishment_hitl_graph.invoke({"plan": plan, "decision": "pending"},
            config={"configurable": {"thread_id": thread_id}})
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
        EvidenceItem(source_type="domain_tool", source_id="sales_orders", metric="daily_sales", value=plan["daily_sales"], unit="件/天", time_range=f"截至 {plan['data_as_of']}", calculation_note=f"{plan['sales_window_days']}天总销量={plan['sales_window_qty']}，实际样本{plan['actual_sample_days']}天"),
        EvidenceItem(source_type="domain_tool", source_id="purchase_orders", metric="open_po_qty", value=plan["open_po_qty"], unit="件"),
        EvidenceItem(source_type="domain_tool", source_id="sales_orders", metric="sales_window_days", value=plan["sales_window_days"], unit="天"),
        EvidenceItem(source_type="domain_tool", source_id="suppliers", metric="lead_time_days", value=plan["lead_time_days"], unit="天", calculation_note=plan["supplier_name"]),
    ]
    evidence.extend(EvidenceItem(source_type="domain_tool", source_id="replenishment_calculator",
        metric=metric, value=plan[metric] if plan[metric] is not None else "本次未包含海外仓", unit=unit)
        for metric, unit in (("overseas_available", "件"), ("domestic_available", "件"),
                             ("overseas_cover_days", "天"), ("transit_days", "天"), ("total_lead_time_days", "天")))
    if scorecard:
        evidence.append(EvidenceItem(source_type="domain_tool", source_id="get_supplier_scorecard",
            metric="on_time_rate", value=round(scorecard["on_time_rate"] * 100, 2), unit="%",
            calculation_note=scorecard["name"]))
    for window, item in plan["sales_windows"].items():
        evidence.append(EvidenceItem(source_type="domain_tool", source_id="sales_orders",
            metric=f"sales_{window}d", value=item["qty"] if item["days"] else "无样本", unit="件",
            calculation_note=f"请求 {window} 天，实际样本 {item['days']} 天"))
    for event in plan["supply_events"]:
        evidence.append(EvidenceItem(source_type="erp_table", source_id=event["ref"],
            metric="supply_qty", value=event["qty"], unit="件", time_range=event["eta"],
            calculation_note=("已锁待发 · " if event["kind"] == "transfer" else "") + (event["reason"] or "计入采购抵扣")))
    evidence.extend(citations)
    if report:
        for i, step in enumerate(report["steps"], 1):
            evidence.append(EvidenceItem(evidence_id=f"CHECK{i}", source_type="domain_tool",
                source_id=step["tool"], metric=step["title"], value=step["summary"]))
    scope_days = plan["overseas_cover_days"] if plan["has_overseas_scope"] else plan["cover_days"]
    scope_label = f"{scope_days} 天" if plan["daily_sales"] else "暂无预测"
    findings = [FindingItem(
        title=f"{plan['sku_code']} 补货风险等级：{plan['risk_level'].upper()}（{'海外可售' if plan['has_overseas_scope'] else '国内覆盖'} {scope_label} vs 总提前期 {plan['total_lead_time_days']} 天）",
        severity=plan["risk_level"],
        detail=f"海外可售 {plan['overseas_available']} 件；国内中转现货 {plan['domestic_available']} 件；"
               f"总提前期 = 工厂 {plan['lead_time_days']} 天 + 头程 {plan['transit_days']} 天；"
               f"海外预计断货日：{plan['overseas_stockout_date'] or '本次未包含海外仓或暂无预测'}；有效在途 {plan['effective_inbound']} 件，已锁待发 {plan['locked_transfer_qty']} 件。",
        sku_code=plan["sku_code"])]
    if not plan["demand_scope"]["resolved"]:
        findings = [FindingItem(title=f"{plan['sku_code']} 供需待核", severity="medium",
                                detail="；".join(plan["blocks"]), sku_code=plan["sku_code"])]
        for item in evidence:
            if item.metric in {"total_available", "overseas_available", "overseas_cover_days",
                                "recommended_qty", "daily_sales"}:
                item.value = None
                item.calculation_note = plan["formula"]
    recommendations = [RecommendationItem(
        action=f"审批通过草稿 {draft_ref.draft_id} 以生成正式采购单" if draft_ref else
               ("；".join(plan["blocks"]) if plan["blocks"] else "核对收货仓、数量和金额后可拟采购草稿"),
        priority=plan["priority"], rationale=plan["formula"], requires_approval=draft_ref is not None)]
    if plan["transfer_alert"] and plan["transit_days"] <= plan["overseas_cover_days"]:
        findings.append(FindingItem(title="国内有现货，建议先发头程", severity="high",
            detail="国内中转仓现有现货，建议同步安排头程发货至海外仓（库存与物流模块），国内库存不等于海外可售。",
            sku_code=plan["sku_code"]))
        recommendations.append(RecommendationItem(action="同步安排国内中转仓头程发货至海外仓（库存与物流模块）",
            priority="P0", rationale=f"国内现货 {plan['domestic_available']} 件，海外仅可售 {plan['overseas_cover_days']} 天，头程需 {plan['transit_days']} 天。",
            requires_approval=True))
    if plan["transfer_alert"] and plan["transit_days"] > plan["overseas_cover_days"]:
        findings.append(FindingItem(title="国内有现货，常规头程赶不上首次断货", severity="high",
            detail="核实加急渠道可行性，避免将国内现货当成海外即时可售。", sku_code=sku_code))
        recommendations.append(RecommendationItem(action="在库存与物流模块核实更快的可用线路",
            priority="P0", rationale=f"海外覆盖 {plan['overseas_cover_days']} 天，头程 {plan['transit_days']} 天。"))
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

    if analysis:
        for item in analysis["forecasts"]:
            evidence.append(EvidenceItem(source_type="erp_table", source_id="sales_orders",
                metric="forecast_qty", value=item.get("qty", "待核实"), unit="件",
                calculation_note=f"{item['store']} · {item['observed']} 个观察日 · 未来 {analysis['horizon']} 天"))
        if analysis["best"] is not None:
            choice = analysis["cases"][analysis["best"]]
            timing = (f"以决策日为基准，{choice['delay']} 天后按{choice['route']}头程采购 {choice['qty']} 件"
                      if choice["qty"] else "暂不新增采购")
            summary += (f"\n\n成本试算 · {timing}，预计少卖 {choice['lost']} 件。"
                        f"对比成本 {analysis['currency']} {choice['total']:.2f}。"
                        + ("历史推演仅供复盘。" if plan["historical"] else "可在采购页选择匹配报价后拟单。"))
            evidence.append(EvidenceItem(source_type="formula", source_id=analysis["version"],
                metric="comparison_cost", value=choice["total"], currency=analysis["currency"],
                calculation_note=f"缺货损失 + 头程运费 + 持有成本 · {analysis['rate_source']}"))
    return AIScenarioResponse(
        scenario="smart_replenishment",
        agent_id="Agent 12",
        owner="procurement",
        decision={**{k: plan[k] for k in ("inputs", "plan_hash", "formula_version", "recommended_qty",
                  "unit_cost", "estimated_amount", "currency", "supplier_name", "blocks", "supply_events", "locked_transfer_qty",
                  "pending_review_qty", "daily_sales", "total_lead_time_days", "overseas_available",
                  "freshness", "shared_supply", "receiving_ids", "packing", "boxes")},
                  "decision_date": plan["decision_date"], "historical": plan["historical"],
                  "demand_scope": plan["demand_scope"], "overseas_cover_days": plan["overseas_cover_days"],
                  "continuous_gap_days": plan["continuous_gap_days"],
                  "overdue_qty": plan["overdue_qty"], "overdue_scenarios": overdue_scenarios(plan),
                  "projection": projection, "strategy": analysis, "recommendation_id": rec_id, "supplier": scorecard,
                  "sales_windows": plan["sales_windows"], "investigation": report},
        summary=summary,
        findings=findings,
        recommendations=recommendations,
        evidence=evidence,
        data_as_of=plan["data_as_of"],
        confidence=0.70 if plan["data_limitations"] else 0.94,
        requires_approval=draft_ref is not None,
        draft_ref=draft_ref,
        limitations=(["采购草稿须经人工审批"] if creating else ["只读诊断，不创建采购草稿"])
            + ["拟单基准未计季节性、促销和质检时长，国内供给抵扣假设可安排转运"] + plan["data_limitations"],
        graph_trace=trace,
        model_used=model,
    )
