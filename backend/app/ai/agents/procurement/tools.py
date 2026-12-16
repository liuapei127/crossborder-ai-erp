from __future__ import annotations

"""
【采购供应链 AI 模块】采购供应链 + 供应商评估工具与 Agent 注册：
- 只读工具：get_supplier_scorecard / get_replenishment_calculation / 供给、销量与头程核查
- Agent 02：供应商评估（P1/P2 轻量）
- Agent 10 / 11 / 12 由 app/ai/graphs/ 中的三个 LangGraph StateGraph 实现并注册到 agent_registry。
"""

from datetime import date, timedelta
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.procurement import decision
from app.domains.procurement.projection import compare_supply
from app.models.entities import Supplier


@tool_registry.register(
    name="get_supplier_scorecard",
    owner="procurement",
    domain="procurement",
    description="查询供应商交期、准时率、质检合格率及规则评分",
)
def get_supplier_scorecard(db: Session, user: UserContext, supplier_id: str | None = None) -> dict:
    stmt = select(Supplier)
    if supplier_id:
        stmt = stmt.where(Supplier.id == supplier_id)
    rows = db.execute(stmt).scalars().all()
    items = []
    for s in rows:
        on_time = float(s.on_time_rate)
        qc = float(s.qc_pass_rate)
        lead_score = max(0.0, 100.0 - (s.lead_time_days - 10) * 2.5)
        composite = round(on_time * 45 + qc * 35 + (lead_score / 100.0) * 20, 1)
        items.append({
            "supplier_id": s.id,
            "code": s.code,
            "name": s.name,
            "lead_time_days": s.lead_time_days,
            "on_time_rate": on_time,
            "qc_pass_rate": qc,
            "rule_score": composite,
            "risk_flag": "watch" if on_time < 0.90 or s.lead_time_days >= 18 else "healthy",
        })
    return {"items": items}


@tool_registry.register(
    name="get_replenishment_calculation",
    owner="procurement",
    domain="procurement",
    mode="calc",
    description="运行确定性智能补货公式，计算日均销量、覆盖天数、有效在途与建议采购量",
)
def get_replenishment_calculation(
    db: Session,
    user: UserContext,
    sku_code: str,
    target_cover_days: int = 30,
    sales_window_days: int = 7,
    warehouse_id: str | None = None,
    transit_days: int = 15,
    store_id: str | None = None,
) -> dict:
    _, _, inputs, scope = decision.resolve_inputs(db, user, dict(
        sku_code=sku_code, target_cover_days=target_cover_days, sales_window_days=sales_window_days,
        warehouse_id=warehouse_id, transit_days=transit_days, store_id=store_id))
    return decision.prepare(db, user, inputs, scope)


def _authorize(user, plan):
    user.require_roles(["buyer", "admin", "approver"])
    if not user.can_view_cost or not user.can_view_money or not decision.accessible(user, plan["scope"]):
        raise PermissionError("无权核查此补货范围")


@tool_registry.register(name="list_supply_events", owner="procurement", domain="procurement",
                        description="逐批核对在途货件、采购未收数量、可售时间与抵扣原因")
def list_supply_events(db, user, *, plan):
    _authorize(user, plan)
    rows = []
    for event in plan["supply_events"]:
        eta = date.fromisoformat(event["eta"]) if event["eta"] else None
        if eta and event["domestic"] and plan["has_overseas_scope"]:
            eta += timedelta(days=plan["transit_days"])
        rows.append({**event, "available_on": eta.isoformat() if eta and event["included"] else None})
    summary = (f"货件在途抵扣 {plan['effective_inbound']} 件，已锁待发抵扣 {plan['locked_transfer_qty']} 件，采购单未收抵扣 {plan['open_po_qty']} 件。"
               f"需求 {plan['demand_during_cycle']} 件，含现货的有效供给 {plan['total_supply']} 件，"
               f"净缺口 {plan['net_shortage']} 件。")
    if plan["stockout_gap_days"]:
        summary += f"首批海外在途到达前预计断货约 {plan['stockout_gap_days']} 天。"
    return {"summary": summary, "events": rows}


@tool_registry.register(name="compare_sales_windows", owner="procurement", domain="procurement",
                        description="比较近 7、14、30 天实际样本、日均销量和待核量")
def compare_sales_windows(db, user, *, plan):
    _authorize(user, plan)
    samples = []
    for window, item in plan["sales_windows"].items():
        days = item["days"]
        label = f"样本 {days} 天，日均 {item['qty'] / days:.2f} 件" if days else "无样本"
        samples.append(f"近 {window} 天{label}")
    samples.append(f"当前窗口含待核 {plan['pending_review_qty']} 件")
    return {"summary": "，".join(samples) + "。"}


@tool_registry.register(name="simulate_replenishment", owner="procurement", domain="procurement",
                        description="固定原采购量、观察期和海外货件 ETA，试算头程变化后的逐日缺口")
def simulate_replenishment(db, user, *, plan, transit_days):
    _authorize(user, plan)
    if type(transit_days) is not int or not 0 <= transit_days <= 90:
        raise ValueError("头程天数须为 0 到 90 的整数")
    projection = compare_supply(plan, transit_override=transit_days)
    if not projection:
        return {"summary": "销量样本不足或未定位到单一海外仓，无法判断缺货时段。", "missing": True}
    combined = next(s for s in projection["scenarios"] if s["name"] == "现货、国内到货转运及采购")
    first = combined["first_gap"]
    message = f"第 {first} 天首次缺货，合计缺货 {combined['gap_days']} 天，预计少卖 {combined['lost_qty']} 件" if first else "预计全程不断货"
    transfer = f"国内现货第 {max(1, transit_days)} 天可售，" if combined["transfer_qty"] else ""
    buy = f"新增采购第 {projection['purchase_day']} 天可售，" if combined["purchase_qty"] else ""
    return {"summary": f"头程 {transit_days} 天，{transfer}{buy}按原建议量和转运假设推演 {projection['days']} 天，{message}。",
            "gaps": combined["gaps"], "lost_qty": combined["lost_qty"], "gap_days": combined["gap_days"]}


@agent_registry.register(
    scenario_key="supplier_evaluation",
    agent_id="Agent 02",
    name="供应商评估",
    owner="procurement",
    priority="P1/P2",
    tech_stack=["Rule Scoring", "LangChain", "Qwen"],
    description="结合交期、准时率、质检合格率做规则评分与风险摘要（样本不足时标注待核实）",
)
def run_agent_02(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    data = get_supplier_scorecard(db, user, supplier_id=params.get("supplier_id"))
    watch = [x for x in data["items"] if x["risk_flag"] == "watch"]
    fallback = (
        f"【演示数据】已基于规则权重（准时率45% + 质检35% + 交期20%）评估 {len(data['items'])} 家供应商："
        f"广州轻旅与深圳优品综合表现良好；义乌智造厨卫厂交期偏长（20天）且准时率 85%，建议列为关注并核实近期交付样本。"
    )
    summary, model_used = invoke_qwen_text(
        "你是跨境供应链采购经理。请基于规则评分表输出简洁供应商表现摘要与待核实风险点，样本不足时不做绝对排名。",
        f"供应商评分：{data}",
        fast=True,
        fallback_text=fallback,
    )
    findings = [
        FindingItem(
            title=f"{w['name']} 交付周期偏长（{w['lead_time_days']}天 / 准时率 {int(w['on_time_rate']*100)}%）",
            severity="medium",
            detail=f"综合规则分 {w['rule_score']}，建议设置更早的补货提前期或备选供应商。",
        )
        for w in watch
    ]
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_supplier_scorecard",
            metric=f"{x['code']}_score",
            value=x["rule_score"],
            calculation_note=f"lead_time={x['lead_time_days']}d, on_time={x['on_time_rate']}, qc={x['qc_pass_rate']}",
        )
        for x in data["items"]
    ]
    return AIScenarioResponse(
        scenario="supplier_evaluation",
        agent_id="Agent 02",
        owner="procurement",
        summary=summary,
        findings=findings,
        recommendations=[RecommendationItem(action="为长交期 SKU 引入第二备选供应商询价", priority="P2", rationale="降低单源延误风险")],
        evidence=evidence,
        data_as_of=date.today().isoformat(),
        confidence=0.78,
        limitations=["演示阶段历史交付批次样本有限，不构成正式年度供应商评级"],
        graph_trace=[GraphStepTrace(node="score_suppliers", summary="按确定性权重计算供应商评分"), GraphStepTrace(node="qwen_summary", summary=model_used)],
        model_used=model_used,
    )
